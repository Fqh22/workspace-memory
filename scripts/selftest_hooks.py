"""Offline Claude Code events against a disposable project and database."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

cli = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "src" / "cli.py")]


def run(*args, event=None):
    result = subprocess.run(
        [*cli, *args], input=json.dumps(event).encode(), capture_output=True, check=True,
    )
    return json.loads(result.stdout)


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    shop = base / "projects" / "shop"
    (shop / "src").mkdir(parents=True)
    (shop.parent / "other").mkdir()
    os.environ.update(
        DSH_RAG_DATA=str(base / "data"), DSH_RAG_DB=str(base / "test.db"),
        DSH_RAG_PROJECTS_ROOT=str(shop.parent), DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
        DSH_RAG_EMBED="off", DSH_RAG_STARTUP_ARCHIVE="0",
    )
    start = {"hook_event_name": "SessionStart", "cwd": str(shop)}
    assert run("claude-hook", event=start) == {}
    (shop / "HANDOFF.md").write_text("Next: Add retry handling to checkout.", encoding="utf8")
    output = run("claude-hook", event=start)["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    assert "Add retry" in output["additionalContext"] and "expected_revision" in output["additionalContext"]
    for project in ("shop", "other"):
        assert run("remember", "--project", project, "--kind", "decision", "--title", project,
                   "--content", "Reuse the key", "--path", "src/pay*.py")["created"]
    edit = dict(start, hook_event_name="PreToolUse", tool_name="Edit")
    for path in ("src/pay.py", str(shop / "src" / "pay.py")):
        output = run("claude-hook", event=dict(edit, tool_input={"file_path": path}))["hookSpecificOutput"]
        assert output["hookEventName"] == "PreToolUse"
        assert "Reuse the key" in output["additionalContext"] and "other" not in output["additionalContext"]
    for path in ("src/cart.py", "../other/src/pay.py", "", None):
        assert run("claude-hook", event=dict(edit, tool_input={"file_path": path})) == {}
    assert run("claude-hook", event=dict(start, cwd=str(base))) == {}
    assert run("claude-hook", event={}) == {}
    assert run("status", "--worktree", str(shop))["matched"]
print("Claude Code hooks OK")
