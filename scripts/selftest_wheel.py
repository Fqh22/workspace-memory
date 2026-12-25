"""Offline wheel acceptance. Run after uv build, with the distribution directory as argument."""

import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

dist = Path(sys.argv[1] if len(sys.argv) > 1 else "dist").resolve()
(w,) = dist.glob("workspace_memory-*.whl")
version = w.name.split("-")[1]
scratch = Path(__file__).resolve().parents[1] / "build" / "wheel-tests"
scratch.mkdir(parents=True, exist_ok=True)
base = Path(tempfile.mkdtemp(dir=scratch, prefix="release-"))
with zipfile.ZipFile(w) as z:
    assert not z.testzip()
    assert {"wm_clients.py", "wm_hooks.py", "wm_onboard.py", "bundle.py"} <= set(z.namelist())
with tarfile.open(w.parent / f"workspace_memory-{version}.tar.gz") as tar:
    assert not any(
        s.endswith((".db", ".sqlite3", "HANDOFF.md", "AGENTS.md", ".env")) for s in tar.getnames()
    )
env = {k: v for k, v in os.environ.items() if not k.startswith(("DSH_RAG_", "WORKSPACE_MEMORY_", "UV_", "GIT_"))}
env.update(
    HOME=str(base / "home"),
    USERPROFILE=str(base / "home"),
    CODEX_HOME=str(base / "home/.codex"),
    UV_NO_CONFIG="1",
    UV_PYTHON_DOWNLOADS="never",
    UV_PYTHON=sys.executable,
    UV_CACHE_DIR=str(base / "cache"),
    TEMP=str(base),
    TMP=str(base),
    TMPDIR=str(base),
    PYTHONIOENCODING="utf-8",
    UV_TOOL_DIR=str(base / "tools"),
    UV_TOOL_BIN_DIR=str(base / "bin"),
    DSH_RAG_DATA=str(base / "data"),
    DSH_RAG_PROJECTS_ROOT=str(base / "projects"),
    DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
    DSH_RAG_DB=str(base / "test.db"),
    DSH_RAG_EMBED="off",
    DSH_RAG_STARTUP_ARCHIVE="0",
)
root = base / "projects" / "shop"
root.mkdir(parents=True)


def call(*args, data="", cwd=root):
    result = subprocess.run(
        args, check=False, cwd=cwd, env=env, input=data.encode(), capture_output=True, timeout=35
    )
    assert not result.returncode, (args, result.stderr.decode("utf8", "replace"), result.stdout[:120])
    return result.stdout.decode("utf8")


def wm(*args):
    return call("uvx", "workspace-memory", *args)


call("uv", "tool", "install", str(w))
env["UV_NO_INDEX"] = "1"
assert wm("--version").strip() == f"workspace-memory {version}"
assert "stdio" in call("uvx", "--from", "workspace-memory", "workspace-memory-server", "--help")
assert "duplicate suppressed" in wm("demo")
call("git", "init", "-q")
(root / "README.md").write_text("# Payment retry example", encoding="utf8")
call("git", "add", "README.md")
call(
    "git",
    "-c",
    "user.name=Fixture",
    "-c",
    "user.email=example@example.invalid",
    "-c",
    "commit.gpgsign=false",
    "commit",
    "-m",
    "Set up payments",
)
print(wm("setup", "both"))
start = time.monotonic()
assert "Created HANDOFF.md" in wm("init")
print("init seconds", round(time.monotonic() - start, 2))
assert "Payment retry example" in wm("resume")
msg = {
    "id": 1,
    "jsonrpc": "2.0",
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
messages = [msg, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
pack_request = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
    "name": "handoff_pack", "arguments": {"project": "shop", "worktree": str(root)},
}}
lite = call("uvx", "workspace-memory", "--lite",
            data="".join(json.dumps(m) + "\n" for m in [*messages, pack_request]))
_, listing, pack = map(json.loads, lite.splitlines())
assert {t["name"] for t in listing["result"]["tools"]} == {
    "handoff_pack", "checkpoint_put", "remember", "recall", "doctor",
}
assert "Payment retry example" in str(pack) and not (base / "last_pack.txt").exists()
env.pop("DSH_RAG_TOOL_PROFILE", None)
env.pop("WORKSPACE_MEMORY_TOOL_PROFILE", None)
server = json.loads((root / ".mcp.json").read_text())["mcpServers"]["workspace-memory"]
assert server["args"] == ["workspace-memory"], server
default_res = call(server["command"], *server["args"], data="".join(json.dumps(m) + "\n" for m in messages))
da, db = map(json.loads, default_res.splitlines())
assert da["result"]["serverInfo"]["version"] == version and len(db["result"]["tools"]) == 13
for profile, count in [("full", 19), ("core", 13), ("lite", 5)]:
    env["DSH_RAG_TOOL_PROFILE"] = profile
    server = json.loads((root / ".mcp.json").read_text())["mcpServers"]["workspace-memory"]
    result = call(server["command"], *server["args"], data="".join(json.dumps(m) + "\n" for m in messages))
    a, b = map(json.loads, result.splitlines())
    assert a["result"]["serverInfo"]["version"] == version and len(b["result"]["tools"]) == count
    print(profile, count)
env.pop("DSH_RAG_TOOL_PROFILE", None)
assert "created" in wm(
    "remember",
    "--project",
    "shop",
    "--kind",
    "decision",
    "--title",
    "Payments",
    "--content",
    "Reuse key",
    "--path",
    "src/pay*.py",
)
for client, config in [("claude", ".claude/settings.local.json"), ("codex", ".codex/hooks.json")]:
    hooks = json.loads((root / config).read_text())["hooks"]

    def trigger(event, hooks=hooks, **kw):
        command = hooks[event][0]["hooks"][0]["command"]
        return json.loads(
            call(
                *command.split(),
                data=json.dumps(dict(hook_event_name=event, cwd=str(root), session_id="test", **kw)),
            )
        )

    assert "Payment retry example" in str(trigger("SessionStart"))
    edit = (
        {"tool_name": "Edit", "tool_input": {"file_path": "src/pay.py"}}
        if client == "claude"
        else {
            "tool_name": "apply_patch",
            "tool_input": {"command": "*** Begin Patch\n*** Add File: src/pay.py\n*** End Patch"},
        }
    )
    assert "Reuse key" in str(trigger("PreToolUse", **edit))
    assert not trigger("PreToolUse", **edit)
print(wm("status", "--stats", "--plain"))
assert not json.loads(wm("doctor"))["errors"]
call("git", "worktree", "add", "--detach", str(base / "projects" / "second"), "HEAD")
second = base / "projects" / "second"
assert "No handoff" in call("uvx", "workspace-memory", "resume", cwd=second)
assert not (second / "HANDOFF.md").exists()
print(wm("uninstall"))
assert (root / "HANDOFF.md").exists() and not (root / ".mcp.json").exists()

# Run both public examples against an installed wheel, away from the checkout.
source = Path(__file__).resolve().parents[1]
for readme, expected in (("README.md", "idempotency key"), ("README_ZH.md", "幂等键")):
    practice = base / readme.replace(".", "-") / "shop"
    practice.mkdir(parents=True)
    env["DSH_RAG_PROJECTS_ROOT"] = str(practice.parent)
    env["DSH_RAG_DB"] = str(practice.parent / "practice.db")
    env["DSH_RAG_DATA"] = str(practice.parent / "data")
    env["DSH_RAG_HANDOFFS_ROOT"] = str(practice.parent / "cards")
    sections = re.findall(r"```sh\n(.*?)\n```", (source / readme).read_text(encoding="utf8"), re.S)
    example, = [block for block in sections if "remember --project shop" in block]
    for line in example.splitlines():
        args = shlex.split(line)
        assert args[:2] == ["uvx", "workspace-memory"] and args[2] in ("init", "remember", "resume")
        result = call(*args, cwd=practice)
    assert expected in result and "1 matching decision" in result, result
    print(readme, "file reminder OK")

call("uvx", "workspace-memory", "setup", "claude", cwd=practice)
call("uvx", "workspace-memory", "setup", "antigravity", cwd=practice)
configs = [".claude/settings.local.json", ".mcp.json", ".agents/mcp_config.json"]
for doc_path in ("docs/install.md", "docs/en/install.md"):
    guide = (source / doc_path).read_text(encoding="utf8")
    examples = [json.loads(raw) for raw in re.findall(r"```json\n(.*?)\n```", guide, re.S)]
    assert len(examples) == len(configs), (doc_path, len(examples))
    for path, documented in zip(configs, examples):
        assert json.loads((practice / path).read_text(encoding="utf8")) == documented, (doc_path, path)
print("Claude hooks and Claude/Antigravity MCP examples match setup in zh and en guides")
call("uvx", "workspace-memory", "setup", "cursor", cwd=practice)
call("uvx", "workspace-memory", "setup", "vscode", cwd=practice)
call("uvx", "workspace-memory", "setup", "gemini", cwd=practice)
call("uvx", "workspace-memory", "setup", "opencode", cwd=practice)
assert (practice / ".cursor/mcp.json").is_file() and (practice / ".vscode/mcp.json").is_file()
assert (practice / ".gemini/settings.json").is_file() and (practice / "opencode.json").is_file()
call("uvx", "workspace-memory", "uninstall", "cursor", cwd=practice)
call("uvx", "workspace-memory", "uninstall", "vscode", cwd=practice)
call("uvx", "workspace-memory", "uninstall", "gemini", cwd=practice)
call("uvx", "workspace-memory", "uninstall", "opencode", cwd=practice)
assert not (practice / ".cursor/mcp.json").exists() and not (practice / ".vscode/mcp.json").exists()
assert not (practice / ".gemini/settings.json").exists() and not (practice / "opencode.json").exists()
print("Cursor/VS Code/Gemini CLI/OpenCode setup and uninstall OK")
print("wheel acceptance OK", version)
