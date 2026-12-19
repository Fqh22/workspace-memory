"""Black-box tests for first run, reversible integration, hook state and lite MCP."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def run(*args, event=None, fail=False, directory=None):
    result = subprocess.run(
        [sys.executable, "-B", str(SRC / "cli.py"), *args],
        check=False,
        cwd=directory or root,
        env=env,
        capture_output=True,
        input=json.dumps(event).encode(),
        timeout=25,
    )
    assert (result.returncode != 0) == fail, (args, result.stderr, result.stdout)
    return result.stdout.decode("utf8")


def event(client, name="PreToolUse", **kwargs):
    data = {
        "cwd": str(root),
        "session_id": "same",
        "hook_event_name": name,
        "tool_name": "Edit",
        "tool_input": {"file_path": "src/pay.py"},
    }
    data.update(kwargs)
    return (
        json.loads(run(client + "-hook", event=data)).get("hookSpecificOutput", {}).get("additionalContext")
    )


def git(*args):
    subprocess.run(["git", "-C", str(root), *args], check=True, env=env, capture_output=True)


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    root = base / "projects" / "sample app"
    root.mkdir(parents=True)
    env = dict(
        os.environ,
        HOME=str(base / "home"),
        USERPROFILE=str(base / "home"),
        CODEX_HOME=str(base / "home/.codex"),
        DSH_RAG_PROJECTS_ROOT=str(root.parent),
        DSH_RAG_DATA=str(base / "data"),
        DSH_RAG_DB=str(base / "test.db"),
        DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
        DSH_RAG_EMBED="off",
        DSH_RAG_DOCTOR_DSH="0",
        DSH_RAG_STARTUP_ARCHIVE="0",
        PYTHONIOENCODING="utf-8",
        DSH_RAG_TOOL_PROFILE="lite",
    )
    git("init", "-q")
    (root / "README.md").write_text("# Checkout\nPrivate body", encoding="utf8")
    (root / "CLAUDE.md").write_text("# token: omitted", encoding="utf8")
    git("add", "README.md")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "Add checkout",
    )
    assert "duplicate suppressed" in run("demo")
    view = run("init", "--dry-run")
    assert "Checkout" in view and "Add checkout" in view
    assert "Private body" not in view and "token: omitted" not in view
    assert ".mcp.json" in run("setup", "both", "--dry-run")
    assert not (base / "data").exists() and not (base / "test.db").exists()
    assert not (root / ".mcp.json").exists() and not (root / "HANDOFF.md").exists()

    claude = root / ".claude/settings.local.json"
    mcp = root / ".mcp.json"
    codex = root / ".codex/config.toml"
    hooks = root / ".codex/hooks.json"
    claude.parent.mkdir()
    codex.parent.mkdir()
    old = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hello"}]}]}}
    claude.write_text(json.dumps(old), encoding="utf8")
    codex.write_bytes(b'# Keep comment\nmodel = "example"')
    hooks.write_text("bad JSON", encoding="utf8")
    run("setup", "both", fail=True)
    assert not mcp.exists() and json.loads(claude.read_bytes()) == old
    hooks.write_text("{}", encoding="utf8")
    run("setup", "both")
    assert "No changes" in run("setup", "both")
    assert json.loads(mcp.read_bytes())["mcpServers"]["workspace-memory"]["command"] == "uvx"
    assert len(json.loads(claude.read_bytes())["hooks"]["SessionStart"]) == 2
    assert "apply_patch" in hooks.read_text()
    if sys.version_info >= (3, 11):
        import tomllib

        assert tomllib.loads(codex.read_text())["mcp_servers"]["workspace-memory"]["command"] == "uvx"
    assert "no event observed" in run("doctor", "--plain")
    run("init")
    handoff = root / "HANDOFF.md"
    saved = handoff.read_bytes()
    assert "preserved" in run("init") and handoff.read_bytes() == saved
    assert "Checkout" in run("resume")
    assert "Checkout" in event("codex", "SessionStart")
    assert "fresh" == json.loads(run("status"))["freshness"]["state"]
    (root / "README.md").write_text("Changed", encoding="utf8")
    assert "Verify this handoff" in run("resume")

    run(
        "remember",
        "--project",
        root.name,
        "--title",
        "Retries",
        "--content",
        "Reuse key",
        "--kind",
        "decision",
        "--path",
        "src/pay*.py",
    )
    assert "Reuse key" in event("claude")
    assert not event("claude")
    assert event("claude", session_id="different")
    assert event("claude", "SessionStart", source="compact")
    assert event("claude")
    patch = "*** Begin Patch\n*** Update File: ../other/pay.py\n*** Add File: src/pay.py\n*** End Patch"
    codex_edit = {"tool_name": "apply_patch", "tool_input": {"command": patch}}
    assert "Reuse key" in event("codex", **codex_edit)
    assert not event("codex", **codex_edit)
    run(
        "remember",
        "--project",
        root.name,
        "--title",
        "New",
        "--content",
        "Keep receipts",
        "--kind",
        "decision",
        "--path",
        "src/pay.py",
    )
    updated = event("claude")
    assert "Keep receipts" in updated and "Reuse key" not in updated
    stats = json.loads(run("status", "--stats"))["activity"]
    assert sum(x["skipped"] for x in stats) >= 3
    assert json.loads(run("doctor"))["onboarding"]["activity"] == stats

    nested = root / "nested"
    (nested / ".git").mkdir(parents=True)
    assert not event("claude", "SessionStart", cwd=str(nested))
    run("init", directory=nested, fail=True)
    assert ".mcp.json" in run("uninstall", "--dry-run") and mcp.exists()
    changed = json.loads(claude.read_bytes())
    changed["newField"] = True
    claude.write_text(json.dumps(changed), encoding="utf8")
    installed = codex.read_bytes()
    codex.write_bytes(installed + b"enabled = true\n")
    run("uninstall", fail=True)
    assert mcp.exists() and b"enabled = true" in codex.read_bytes()
    codex.write_bytes(installed)
    run("uninstall")
    assert "No changes" in run("uninstall")
    assert not mcp.exists() and json.loads(hooks.read_bytes()) == {}
    assert json.loads(claude.read_bytes()) == dict(old, newField=True)
    assert codex.read_bytes() == b'# Keep comment\nmodel = "example"'
    assert handoff.read_bytes() == saved
    handoff.write_bytes(b"manual")
    run("init")
    assert handoff.read_bytes() == b"manual"
    mcp.write_text('{"mcpServers":{"workspace-memory":{"command":"custom"}}}', encoding="utf8")
    run("setup", "claude", fail=True)
    assert "custom" in mcp.read_text()

    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "work_claim"}},
    ]
    out = subprocess.run(
        [sys.executable, "-B", str(SRC / "server.py")],
        cwd=root,
        env=env,
        input="".join(json.dumps(m) + "\n" for m in messages).encode(),
        capture_output=True,
        check=True,
        timeout=15,
    )
    tools, denied = map(json.loads, out.stdout.splitlines())
    assert {t["name"] for t in tools["result"]["tools"]} == {
        "handoff_pack",
        "checkpoint_put",
        "remember",
        "recall",
        "doctor",
    }
    assert denied["error"]["code"] == -32601
print("First run, rollback, nested repositories, session deduplication and lite MCP OK")
