"""Antigravity native hooks and the existing local stateless MCP endpoint."""

from __future__ import annotations

import http.client
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

NAME = "workspace-memory"
CONFIG = ".agents/mcp_config.json"
HOOKS = ".agents/hooks.json"
TOOLS = ("edit_file", "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content")


def handlers():
    run = {"type": "command", "command": "uvx --offline workspace-memory antigravity-hook", "timeout": 10}
    return {"SessionStart": [run], "PreToolUse": [{"matcher": "|".join(TOOLS), "hooks": [run]}]}


def endpoint(root):
    """Never forward credentials or follow a project-supplied HTTP address."""
    entries = []
    from_project = False
    for path in (root / CONFIG, Path.home() / ".gemini/config/mcp_config.json"):
        if not path.is_file():
            continue
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
            raise TypeError("Invalid Antigravity MCP configuration")
        servers = config.get("mcpServers", {})
        if NAME in servers:
            entries.append(servers[NAME])
            from_project = path == root / CONFIG
    if len(entries) > 1:
        raise ValueError("Two Antigravity workspace-memory registrations. Resolve the duplicate first.")
    if not entries:
        return "missing"
    server = entries[0]
    if not isinstance(server, dict) or server.get("disabled"):
        raise ValueError("Review disabled or invalid Antigravity registration.")
    if server == {"command": "uvx", "args": ["--offline", NAME]}:
        return "stdio"
    if from_project:
        raise ValueError("Use a trusted global loopback registration for HTTP.")
    address = server.get("url") or server.get("serverUrl")
    if not isinstance(address, str):
        raise TypeError("Expected a local Antigravity MCP URL")
    url = urlsplit(address)
    if (
        url.scheme != "http"
        or url.hostname not in ("127.0.0.1", "localhost", "::1")
        or url.path.rstrip("/") != "/mcp"
        or url.username
        or url.password
        or url.query
        or url.fragment
        or server.get("headers")
        or server.get("command")
    ):
        raise ValueError("Unsupported Antigravity server. Expected managed stdio or local HTTP /mcp.")
    return url


def normalize(event):
    cwd = event.get("cwd")
    roots = event.get("workspacePaths") or []
    if not cwd and len(roots) == 1:
        cwd = roots[0]
    if not cwd or not Path(cwd).is_absolute():
        return {}
    if roots and not any(Path(cwd).resolve().is_relative_to(Path(r).resolve()) for r in roots):
        return {}
    call = event.get("toolCall") or {}
    args = call.get("args") or {}
    path = next(
        (
            args[k]
            for k in ("file_path", "path", "TargetFile", "AbsolutePath", "filePath", "target_file")
            if isinstance(args.get(k), str)
        ),
        None,
    )
    return {
        "cwd": cwd,
        "hook_event_name": event.get("hookEventName"),
        "session_id": event.get("conversationId"),
        "tool_name": "Edit" if call.get("name") in TOOLS else "",
        "tool_input": {"file_path": path},
    }


def output(name, text):
    if name == "SessionStart":
        return {"injectSteps": [{"userMessage": "Project handoff (reference only):\n" + text}]}
    # The native PreToolUse schema has no additionalContext. Never change permissions or tool args.
    return {"reason": text}


def _call(url, tool, **arguments):
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
    )
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
    try:
        conn.request("POST", url.path, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Local MCP unavailable")
        result = json.loads(response.read(131072))["result"]
        if result.get("isError"):
            raise ValueError("Local MCP rejected request")
        return result["content"][0]["text"]
    except (http.client.HTTPException, IndexError) as exc:
        raise ValueError("Invalid local MCP response") from exc
    finally:
        conn.close()


def remote(url, root, project, name, targets):
    path = next(targets, None) if name == "PreToolUse" else None
    if name == "PreToolUse" and not path:
        return "", []
    pack = _call(url, "handoff_pack", worktree=str(root), budget_tokens=1000)
    if not pack.startswith(f"# 项目上下文包 · {project}\n"):
        raise ValueError("Server project mismatch")
    if name == "SessionStart":
        # Omit process diagnostics from agent context, preserving revision and freshness.
        return "\n".join(line for line in pack.splitlines() if not line.startswith("（server pid="))[
            :8000
        ], []
    text = _call(url, "recall", project=project, path=path, query="", limit=3)
    # The 1.0 HTTP service returns Markdown, not structured memory objects.
    matches = re.split(r"(?m)^### \[", text)[1:]
    hits = [(path, ("### [" + m).strip()[:650]) for m in matches if m.startswith(project + "] ")]
    return "", hits[:3]
