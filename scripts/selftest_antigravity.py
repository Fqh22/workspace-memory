"""Exercise native Antigravity hooks against isolated stdio and local HTTP stores."""

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

src = Path(__file__).resolve().parents[1] / "src"


def run(*args, event=None, fail=False):
    proc = subprocess.run(
        [sys.executable, "-B", str(src / "cli.py"), *args],
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        input=json.dumps(event).encode(),
        timeout=15,
    )
    assert bool(proc.returncode) == fail, proc.stderr
    return json.loads(proc.stdout) if event else proc.stdout


def hook(name, session="a", tool="edit_file", arg_key="Path", target=None):
    return run(
        "antigravity-hook",
        event={
            "hookEventName": name,
            "cwd": str(root),
            "workspacePaths": [str(root)],
            "conversationId": session,
            "toolCall": {"name": tool, "args": {arg_key: target or str(root / "src/pay.py")}},
        },
    )


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    root = base / "projects/shop"
    root.mkdir(parents=True)
    (root / "HANDOFF.md").write_text("Next: Test retries.", encoding="utf8")
    env = dict(
        os.environ,
        HOME=str(base),
        USERPROFILE=str(base),
        CODEX_HOME=str(base / ".codex"),
        DSH_RAG_PROJECTS_ROOT=str(root.parent),
        DSH_RAG_DATA=str(base / "state"),
        DSH_RAG_DB=str(base / "local.db"),
        DSH_RAG_HANDOFFS_ROOT=str(base / "cards"),
        DSH_RAG_STARTUP_ARCHIVE="0",
        DSH_RAG_TOKEN="",
        DSH_RAG_EMBED="off",
        DSH_RAG_DOCTOR_DSH="0",
    )
    cfg = root / ".agents/mcp_config.json"
    hooks = root / ".agents/hooks.json"
    args = (
        "remember",
        "--project",
        "shop",
        "--kind",
        "decision",
        "--title",
        "Retry",
        "--path",
        "src/pay.py",
        "--content",
    )
    run(*args, "LOCAL-ONLY")
    run("setup", "antigravity", "--dry-run")
    assert not cfg.exists() and not hooks.exists()
    run("setup", "antigravity")
    assert cfg.exists() and json.loads(hooks.read_bytes())["workspace-memory"]["SessionStart"]
    assert b"No changes" in run("setup", "antigravity")
    assert "Test retries" in hook("SessionStart")["injectSteps"][0]["userMessage"]
    assert "LOCAL-ONLY" in hook("PreToolUse")["reason"]
    queued = hook("PreInvocation")
    assert "LOCAL-ONLY" in queued["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert hook("PreInvocation") == {}
    assert hook("PreToolUse") == {}
    assert hook("PreToolUse", "a2", tool="write_file", arg_key="Path") and "LOCAL-ONLY" in hook("PreInvocation", "a2")["injectSteps"][0]["systemMessage"]["systemMessage"]
    run("uninstall", "antigravity")
    assert not cfg.exists() and not hooks.exists()

    global_cfg = base / ".gemini/config/mcp_config.json"
    global_cfg.parent.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    host = f"127.0.0.1:{port}"
    original = json.dumps({"mcpServers": {"workspace-memory": {"url": f"http://{host}/mcp"}}}).encode()
    global_cfg.write_bytes(original)
    hooks.write_bytes(b'{"other": {}}')
    run("setup", "antigravity")
    assert not cfg.exists()
    env["DSH_RAG_DB"] = str(base / "server.db")
    run(*args, "HTTP-ONLY")
    server = subprocess.Popen(
        [sys.executable, "-B", str(src / "server.py"), "--http", host],
        env=env,
        cwd=root,
        stderr=subprocess.DEVNULL,
    )
    try:
        env["DSH_RAG_DB"] = str(base / "local.db")
        ready = False
        for _ in range(100):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                conn.request("GET", "/healthz")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)
        assert ready, "HTTP server failed to start"
        assert "Test retries" in hook("SessionStart", "b")["injectSteps"][0]["userMessage"]
        result = hook("PreToolUse", "b")
        assert (
            set(result) == {"reason"}
            and "HTTP-ONLY" in result["reason"]
            and "LOCAL-ONLY" not in result["reason"]
        )
        queued_http = hook("PreInvocation", "b")
        assert "HTTP-ONLY" in queued_http["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert hook("PreInvocation", "b") == {}
        assert not hook("PreToolUse", "b")
        assert (
            json.loads(run("doctor"))["onboarding"]["clients"]["antigravity"]["transport"]
            == "loopback-http"
        )
        run("setup", "codex")
        assert b"uses loopback-http while codex uses local stdio" in run("doctor", "--plain")
        run("uninstall", "codex")
    finally:
        server.terminate()
        server.wait(timeout=8)
    assert hook("PreToolUse", "offline") == {}
    run("uninstall", "antigravity")
    assert global_cfg.read_bytes() == original and json.loads(hooks.read_bytes()) == {"other": {}}
    global_cfg.write_bytes(original.replace(b"127.0.0.1", b"example.invalid"))
    run("setup", "antigravity", fail=True)
print("Antigravity isolated stdio, HTTP reuse, deduplication, offline and rollback OK")
