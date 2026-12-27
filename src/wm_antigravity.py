"""Antigravity native hooks and the existing local stateless MCP endpoint."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

NAME = "workspace-memory"
CONFIG = ".agents/mcp_config.json"
HOOKS = ".agents/hooks.json"
TOOLS = ("edit_file", "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content")
_ID_RE = re.compile(r"\bid:\s*(\d+)\b")


def handlers():
    run = {"type": "command", "command": "uvx --offline workspace-memory antigravity-hook", "timeout": 10}
    return {
        "SessionStart": [run],
        "PreToolUse": [{"matcher": "|".join(TOOLS), "hooks": [run]}],
        "PreInvocation": [run],
        "Stop": [run],
    }


def legacy_handlers():
    """Previous managed Antigravity hook layouts accepted for clean upgrade and uninstall."""
    run = {"type": "command", "command": "uvx --offline workspace-memory antigravity-hook", "timeout": 10}
    base = {
        "SessionStart": [run],
        "PreToolUse": [{"matcher": "|".join(TOOLS), "hooks": [run]}],
    }
    return (base, {**base, "PreInvocation": [run]})


def is_managed_hooks(actual):
    return actual == handlers() or actual in legacy_handlers()


def _loopback_http(address, server):
    if not isinstance(address, str):
        raise TypeError("Expected a local MCP URL")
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
        or server.get("http_headers")
        or server.get("bearer_token_env_var")
        or server.get("command")
    ):
        raise ValueError("Unsupported local MCP server. Expected managed stdio or local HTTP /mcp.")
    return url


def _parse_toml_fallback(text):
    """Minimal safe parser for [mcp_servers.workspace-memory] on Python 3.10 without tomllib."""
    section = None
    servers = {}
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            if not line.endswith("]"):
                raise ValueError("Unclosed TOML table header")
            header = line[1:-1].strip()
            section = header if header in ("mcp_servers.workspace-memory", 'mcp_servers."workspace-memory"') else None
            if section and NAME not in servers:
                servers[NAME] = {}
            continue
        if section and "=" in line:
            k, _, v = line.partition("=")
            key, val = k.strip(), v.strip()
            if val in ("true", "false"):
                servers[NAME][key] = val == "true"
            elif len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                servers[NAME][key] = val[1:-1]
            elif val.startswith("[") and val.endswith("]"):
                try:
                    servers[NAME][key] = json.loads(val.replace("'", '"'))
                except ValueError as exc:
                    raise ValueError("Invalid TOML array value") from exc
            elif val.startswith("{") and val.endswith("}"):
                servers[NAME][key] = val
            elif re.fullmatch(r"-?\d+(?:\.\d+)?", val):
                servers[NAME][key] = float(val) if "." in val else int(val)
            else:
                raise ValueError("Invalid TOML value")
    return {"mcp_servers": servers} if servers else {}


def _load_toml(path):
    text = path.read_text(encoding="utf-8-sig")
    try:
        import tomllib
    except ImportError:
        return _parse_toml_fallback(text)
    return tomllib.loads(text)


def _is_managed_stdio(server):
    return (
        isinstance(server, dict)
        and server.get("command") == "uvx"
        and server.get("args") in ([NAME], ["--offline", NAME])
        and not server.get("url")
        and not server.get("serverUrl")
    )


def codex_endpoint(root):
    """Detect whether Codex should reuse a trusted global loopback HTTP /mcp server or local stdio."""
    project_cfg = root / ".codex/config.toml"
    project_stdio = False
    if project_cfg.is_file():
        data = _load_toml(project_cfg)
        servers = data.get("mcp_servers", {}) if isinstance(data, dict) else {}
        if isinstance(servers, dict) and NAME in servers:
            server = servers[NAME]
            if isinstance(server, dict):
                if server.get("enabled", True) is False:
                    return "disabled"
                if server.get("url"):
                    raise ValueError("Use a trusted global loopback registration for Codex HTTP.")
                project_stdio = _is_managed_stdio(server)
            if not project_stdio:
                raise ValueError("Review custom Codex workspace-memory registration.")
    codex_home_env = os.environ.get("CODEX_HOME", "").strip()
    codex_home = Path(codex_home_env).expanduser() if codex_home_env else Path.home() / ".codex"
    global_cfg = codex_home / "config.toml"
    if global_cfg.is_file():
        try:
            data = _load_toml(global_cfg)
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError("Invalid global Codex config.toml. Review before setup.") from exc
        servers = data.get("mcp_servers", {}) if isinstance(data, dict) else {}
        if isinstance(servers, dict) and NAME in servers:
            server = servers[NAME]
            if isinstance(server, dict):
                if server.get("enabled", True) is False:
                    return "disabled"
                if _is_managed_stdio(server):
                    return "stdio"
                if server.get("url"):
                    if project_stdio:
                        raise ValueError("Codex project stdio conflicts with global HTTP. Keep one registration.")
                    return _loopback_http(server["url"], server)
            raise ValueError("Review custom global Codex workspace-memory registration.")
    return "stdio" if project_stdio else "missing"


def endpoint(root):
    return registration(root)[0]


def registration(root):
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
    managed_entries = (
        {"command": "uvx", "args": [NAME]},
        {"command": "uvx", "args": ["--offline", NAME]},
    )
    if len(entries) > 1:
        if entries[0] in managed_entries and entries[1] in managed_entries:
            return "stdio", "duplicate"
        raise ValueError("Conflicting Antigravity registrations in .agents/mcp_config.json and ~/.gemini/config/mcp_config.json.")
    if not entries:
        return "missing", "none"
    server = entries[0]
    if not isinstance(server, dict) or server.get("disabled"):
        raise ValueError("Review disabled or invalid Antigravity registration.")
    if server in managed_entries:
        return "stdio", "project" if from_project else "global"
    if from_project:
        raise ValueError("Use a trusted global loopback registration for HTTP.")
    return _loopback_http(server.get("url") or server.get("serverUrl"), server), "global"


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
            for k in ("Path", "file_path", "path", "TargetFile", "AbsolutePath", "filePath", "target_file")
            if isinstance(args.get(k), str)
        ),
        None,
    )
    return {
        "cwd": cwd,
        "hook_event_name": event.get("hookEventName"),
        "session_id": event.get("conversationId"),
        "source": event.get("source"),
        "tool_name": "Edit" if call.get("name") in TOOLS else "",
        "tool_input": {"file_path": path},
    }


def output(name, text):
    if name == "SessionStart":
        return {"injectSteps": [{"userMessage": "Project handoff (reference only):\n" + text}]}
    if name == "PreInvocation":
        return {
            "injectSteps": [
                {"systemMessage": {"systemMessage": "Path-scoped project decisions (reference only):\n" + text}}
            ]
        }
    # The native PreToolUse schema has no additionalContext. Never change permissions or tool args.
    return {"reason": text}


def _call(url, tool, **arguments):
    import http.client

    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
    )
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=0.25)
    try:
        # A stopped loopback server can take seconds to refuse a connection on Windows.
        conn.connect()
        conn.sock.settimeout(3)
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


def select_rules(groups):
    """Give each file a first choice before filling the remaining reminder slots."""
    first, extra = {}, {}
    for path, rules in groups:
        took_one = False
        for rule in rules:
            key = rule if isinstance(rule, str) else rule.id
            if key in first:
                continue
            if not took_one:
                first[key] = (path, rule)
                took_one = True
                if len(first) == 3:
                    return list(first.values())
            else:
                extra.setdefault(key, (path, rule))
    return [*first.values(), *(v for k, v in extra.items() if k not in first)][:3]


def _pack_matches_project(pack, project):
    pl = project.lower()
    head = pack.split("\n", 1)[0].lower()
    return head in (f"# project context pack · {pl}", f"# 项目上下文包 · {pl}")


def _block_allowed(block_tail: str, project: str) -> bool:
    low = block_tail.lower()
    return any(low.startswith(p.lower() + "] ") for p in (project, "工作区", "workspace"))


def _pack_is_empty(pack: str) -> bool:
    markers = (
        "No handoff yet",
        "还没有交接卡",
        "No structured state yet",
        "还没有结构化状态",
    )
    has_empty_marker = any(m in pack for m in markers)
    has_claims = ("active claim" in pack.lower()) or ("在途" in pack)
    return has_empty_marker and not has_claims


def remote(url, root, project, name, targets):
    paths = list(dict.fromkeys(targets)) if name == "PreToolUse" else []
    if name == "PreToolUse" and not paths:
        return "", []
    pack = _call(url, "handoff_pack", worktree=str(root), budget_tokens=1000)
    if not _pack_matches_project(pack, project):
        raise ValueError("Server project mismatch")
    if name == "SessionStart":
        if _pack_is_empty(pack):
            return "", []
        return "\n".join(
            line for line in pack.splitlines()
            if not line.startswith(("（server pid=", "(server pid="))
        )[:8000], []

    import projects as projects_mod

    def ws_rel(path):
        try:
            return (root / path).resolve().relative_to(projects_mod.PROJECTS_ROOT.resolve()).as_posix()
        except (OSError, ValueError, RuntimeError):
            return f"{root.name}/{path}".replace("\\", "/")

    def fetch(path):
        try:
            text = _call(
                url, "recall", project=project, path=path, query="", limit=3,
                include_workspace=True, workspace_path=ws_rel(path), record_usage=False,
            )
        except ValueError as exc:
            if "rejected" not in str(exc):
                raise
            try:
                text = _call(
                    url, "recall", project=project, path=path, query="", limit=3,
                    include_workspace=True, workspace_path=ws_rel(path),
                )
            except ValueError as exc2:
                if "rejected" not in str(exc2):
                    raise
                text = _call(url, "recall", project=project, path=path, query="", limit=3)
        # The HTTP service returns Markdown, not structured memory objects.
        matches = re.split(r"(?m)^### \[", text)[1:]
        for m in matches:
            if not _block_allowed(m, project):
                continue
            yield ("### [" + m).strip()[:650]
    return "", select_rules((path, fetch(path)) for path in paths)


def extract_id(block):
    m = _ID_RE.search(block) if isinstance(block, str) else None
    return int(m.group(1)) if m else None


def remote_store_id(url):
    """Return a verified store identity or None when the server cannot be checked."""
    import http.client

    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=0.25)
    try:
        conn.connect()
        conn.sock.settimeout(1)
        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        if resp.status == 200:
            data = json.loads(resp.read(4096))
            if isinstance(data, dict) and isinstance(data.get("store_id"), str) and data["store_id"]:
                return data["store_id"]
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        conn.close()
    return None


def remote_by_ids(url, root, project, ids, *, record_usage=True):
    """Exact-ID batch re-verification against active server state (with v1.0/v1.2.0 fallback)."""
    wanted = [int(i) for i in dict.fromkeys(ids) if isinstance(i, int) and not isinstance(i, bool) and i > 0][:10]
    if not wanted:
        return []
    pack = _call(url, "handoff_pack", worktree=str(root), budget_tokens=200)
    if not _pack_matches_project(pack, project):
        raise ValueError("Server project mismatch")
    try:
        text = _call(url, "recall", project=project, query="", ids=wanted, include_workspace=True, record_usage=record_usage)
    except ValueError as exc:
        if "rejected" not in str(exc):
            raise
        try:
            text = _call(url, "recall", project=project, query="", ids=wanted, include_workspace=True)
        except ValueError as exc0:
            if "rejected" not in str(exc0):
                raise
            # Backward compatibility: older HTTP servers reject include_workspace or ids.
            try:
                text = _call(url, "recall", project=project, query="", ids=wanted)
            except ValueError as exc1:
                if "rejected" not in str(exc1):
                    raise
                try:
                    text = _call(url, "memory_recent", project=project, limit=50)
                except ValueError as exc2:
                    if "rejected" in str(exc2):
                        return []
                    raise
    matches = re.split(r"(?m)^### \[", text)[1:]
    wanted_set = set(wanted)
    out = []
    for m in matches:
        if not _block_allowed(m, project):
            continue
        block = ("### [" + m).strip()[:650]
        mid = extract_id(block)
        if mid in wanted_set:
            out.append(block)
            if len(out) >= 3:
                break
    return out
