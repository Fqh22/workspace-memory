"""Merge project-local integrations and track ownership without copying user secrets."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

import paths
import projects
import wm_antigravity as ag

NAME = "workspace-memory"
FILES = {
    "claude": (".mcp.json", ".claude/settings.local.json"),
    "antigravity": (ag.CONFIG, ag.HOOKS),
    "codex": (".codex/config.toml", ".codex/hooks.json"),
    "cursor": (".cursor/mcp.json",),
    "vscode": (".vscode/mcp.json",),
    "gemini": (".gemini/settings.json",),
    "opencode": ("opencode.json",),
}
MCP = {"command": "uvx", "args": [NAME]}
LEGACY_MCP = {"command": "uvx", "args": ["--offline", NAME]}
MANAGED_MCPS = (MCP, LEGACY_MCP)
OPENCODE_SCHEMA = "https://opencode.ai/config.json"
OPENCODE_MCP = {"type": "local", "command": ["uvx", NAME]}
OPENCODE_LEGACY_MCP = {"type": "local", "command": ["uvx", "--offline", NAME]}
OPENCODE_MANAGED_MCPS = (OPENCODE_MCP, OPENCODE_LEGACY_MCP)
BLOCK = (
    "# workspace-memory:begin\n[mcp_servers.workspace-memory]\n"
    'command = "uvx"\nargs = ["workspace-memory"]\n# workspace-memory:end\n'
)
LEGACY_BLOCK = (
    "# workspace-memory:begin\n[mcp_servers.workspace-memory]\n"
    'command = "uvx"\nargs = ["--offline", "workspace-memory"]\n# workspace-memory:end\n'
)
KNOWN_BLOCKS = (BLOCK, "\n" + BLOCK, LEGACY_BLOCK, "\n" + LEGACY_BLOCK)


def _hooks(client):
    run = {"type": "command", "timeout": 10, "command": f"uvx --offline {NAME} {client}-hook"}
    return {
        "SessionStart": {"hooks": [run]},
        "PreToolUse": {
            "matcher": "apply_patch" if client == "codex" else "Edit|Write|MultiEdit",
            "hooks": [run],
        },
    }


def _check_no_redirect(path: Path, base: Path | None = None) -> None:
    """Reject symlinks inside the target root while allowing symlinked ancestor directories."""
    if base is not None:
        base_abs = base.absolute()
        base_res = base.resolve()
        try:
            rel = path.absolute().relative_to(base_abs)
        except ValueError as exc:
            raise ValueError(f"Refusing redirected config: {path.name}") from exc
        cur = base_abs
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise ValueError(f"Refusing redirected config: {path.name}")
        if not path.resolve().is_relative_to(base_res):
            raise ValueError(f"Refusing redirected config: {path.name}")
        return
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"Refusing redirected config: {path.name}")


def _read(path: Path, base: Path | None = None):
    _check_no_redirect(path, base)
    return path.read_bytes() if path.exists() else None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return obj


def _json(raw):
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique) if raw else {}
    if not isinstance(data, dict):
        raise TypeError("Expected JSON object")
    return data


def _dump(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _toml(raw, owned, remove):
    text = (raw or b"").decode("utf-8")
    block = owned.get("block", BLOCK)
    if block not in KNOWN_BLOCKS:
        raise ValueError("Invalid setup receipt")
    if remove:
        if "block" not in owned:
            return raw
        if text.count(block) != 1:
            raise ValueError("Codex managed block changed. Review .codex/config.toml.")
        before, _, after = text.partition(block)
        following = next(
            (
                line.strip()
                for line in after.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ),
            "",
        )
        if following and not following.startswith("["):
            raise ValueError("Codex MCP table extended. Review before uninstall.")
        rest = before + after
        if rest.strip() and "mcp_servers.workspace-memory" in rest:
            raise ValueError("Review custom workspace-memory sections before uninstall.")
        return rest.encode()
    if text.count(BLOCK) == 1:
        if "block" in owned and block not in text:
            raise ValueError("Codex config changed. Review the managed block.")
        return raw
    if text.count(LEGACY_BLOCK) == 1:
        if "block" in owned and block not in text:
            raise ValueError("Codex config changed. Review the managed block.")
        return raw
    if "block" in owned or "workspace-memory:begin" in text:
        raise ValueError("Codex configuration changed. Review the managed block.")
    if text.strip():
        try:
            import tomllib
        except ImportError:
            if "mcp_servers" in text:
                raise ValueError("Use Python 3.11+ to merge an existing Codex MCP config.")
        else:
            servers = tomllib.loads(text).get("mcp_servers", {})
            if not isinstance(servers, dict):
                raise TypeError("Invalid Codex mcp_servers table")
            if NAME in servers:
                if servers[NAME] in MANAGED_MCPS:
                    return raw
                raise ValueError("Existing Codex workspace-memory server differs. Not overwritten.")
            tomllib.loads(text + "\n" + BLOCK)
    owned["block"] = ("" if not text or text.endswith("\n") else "\n") + BLOCK
    return (text + owned["block"]).encode()


def _edit(raw, rel, client, owned, remove, root):
    if remove and (not owned or raw is None):
        return raw
    if client == "antigravity":
        config = _json(raw)
        if rel == ag.HOOKS and not remove:
            shared = Path.home() / ".gemini/config/hooks.json"
            if shared.is_file() and NAME in shared.read_text(encoding="utf-8-sig"):
                raise ValueError("Review existing global Antigravity hook before setup.")
        if rel == ag.CONFIG:
            if not remove:
                route, source = ag.registration(root)
                if source == "duplicate" and owned.get(NAME):
                    new = _edit(raw, rel, client, owned, True, root)
                    owned.clear()
                    return new
                if route != "missing":
                    return raw
            if not remove and "mcpServers" not in config:
                owned["container"] = True
            section = config.setdefault("mcpServers", {})
            expected_entries = MANAGED_MCPS
            target_entry = MCP
        else:
            section = config
            expected_entries = (ag.handlers(),)
            target_entry = ag.handlers()
        if not isinstance(section, dict):
            raise TypeError(f"Invalid {rel}")
        is_hooks = rel == ag.HOOKS
        if NAME in section:
            managed = ag.is_managed_hooks(section[NAME]) if is_hooks else section[NAME] in expected_entries
            if not managed:
                raise ValueError(f"Existing {NAME} in {rel} differs. Review before changing it.")
        if remove:
            if NAME not in section:
                return raw
            del section[NAME]
            if not section and owned.get("container"):
                del config["mcpServers"]
        elif NAME in section and (section[NAME] == target_entry if not is_hooks else section[NAME] == target_entry):
            return raw
        else:
            section[NAME] = target_entry
            owned[NAME] = True
        new, empty = _dump(config), not config
    elif client in ("cursor", "vscode", "gemini"):
        config = _json(raw)
        container_key = "servers" if client == "vscode" else "mcpServers"
        expected_entries = (
            (dict(MCP, type="stdio"), dict(LEGACY_MCP, type="stdio"))
            if client == "vscode"
            else MANAGED_MCPS
        )
        target_entry = expected_entries[0]
        if not remove and container_key not in config:
            owned["container"] = True
        section = config.setdefault(container_key, {})
        if not isinstance(section, dict):
            raise TypeError(f"Invalid {container_key} in {rel}")
        if remove:
            if not (owned.get(NAME) and NAME in section):
                return raw
            if section[NAME] not in expected_entries:
                raise ValueError(f"{client} MCP entry changed. Review before uninstall.")
            del section[NAME]
            if not section and owned.get("container"):
                del config[container_key]
        elif NAME not in section:
            section[NAME] = target_entry
            owned[NAME] = True
        elif section[NAME] in expected_entries:
            return raw
        else:
            raise ValueError(f"Existing {client} workspace-memory server differs. Not overwritten.")
        new, empty = _dump(config), not config
    elif client == "opencode":
        config = _json(raw)
        if remove:
            if not owned.get(NAME):
                return raw
            mcp_section = config.get("mcp")
            servers = mcp_section.get("servers") if isinstance(mcp_section, dict) else None
            if not isinstance(servers, dict) or NAME not in servers:
                return raw
            if servers[NAME] not in OPENCODE_MANAGED_MCPS:
                raise ValueError("opencode MCP entry changed. Review before uninstall.")
            del servers[NAME]
            if not servers and owned.get("servers_container"):
                del mcp_section["servers"]
            if not mcp_section and owned.get("mcp_container"):
                del config["mcp"]
            if (
                owned.get("schema")
                and config.get("$schema") == OPENCODE_SCHEMA
                and set(config.keys()) == {"$schema"}
            ):
                del config["$schema"]
        else:
            mcp_section = config.get("mcp")
            if mcp_section is not None and not isinstance(mcp_section, dict):
                raise TypeError(f"Invalid mcp in {rel}")
            if isinstance(mcp_section, dict) and NAME in mcp_section:
                raise ValueError(
                    "Existing deprecated mcp.workspace-memory in opencode.json. "
                    "Migrate to mcp.servers.workspace-memory before setup."
                )
            servers = mcp_section.get("servers") if isinstance(mcp_section, dict) else None
            if servers is not None and not isinstance(servers, dict):
                raise TypeError(f"Invalid mcp.servers in {rel}")
            if isinstance(servers, dict) and NAME in servers:
                if servers[NAME] in OPENCODE_MANAGED_MCPS:
                    return raw
                raise ValueError("Existing opencode workspace-memory server differs. Not overwritten.")
            if "$schema" not in config:
                config["$schema"] = OPENCODE_SCHEMA
                owned["schema"] = True
            if "mcp" not in config:
                owned["mcp_container"] = True
            mcp_section = config.setdefault("mcp", {})
            if "servers" not in mcp_section:
                owned["servers_container"] = True
            servers = mcp_section.setdefault("servers", {})
            servers[NAME] = OPENCODE_MCP
            owned[NAME] = True
        new, empty = _dump(config), not config
    elif rel.endswith(".toml"):
        if not remove:
            route = ag.codex_endpoint(root)
            if route == "disabled":
                raise ValueError("Codex workspace-memory is disabled. Review its configuration before setup.")
            if route not in ("missing", "stdio"):
                return raw
        new = _toml(raw, owned, remove)
        empty = not new
    else:
        config = _json(raw)
        server = rel == ".mcp.json"
        key = "mcpServers" if server else "hooks"
        if not remove and key not in config:
            owned["container"] = True
        section = config.setdefault(key, {})
        if not isinstance(section, dict):
            raise TypeError(f"Invalid {key} in {rel}")
        changed = False
        if server:
            expected_claude = (
                dict(MCP, type="stdio"),
                MCP,
                dict(LEGACY_MCP, type="stdio"),
                LEGACY_MCP,
            )
            if remove:
                if owned.get(NAME) and NAME in section:
                    if section[NAME] not in expected_claude:
                        raise ValueError("Claude MCP entry changed. Review before uninstall.")
                    del section[NAME]
                    changed = True
            elif NAME not in section:
                section[NAME] = dict(MCP, type="stdio")
                owned[NAME] = True
                changed = True
            elif section[NAME] not in expected_claude:
                raise ValueError("Existing Claude workspace-memory server differs. Not overwritten.")
        else:
            for event, entry in _hooks(client).items():
                entries = section.get(event, [])
                if not isinstance(entries, list) or any(
                    not isinstance(group, dict)
                    or not isinstance(group.get("hooks"), list)
                    or any(not isinstance(h, dict) for h in group["hooks"])
                    for group in entries
                ):
                    raise ValueError(f"Invalid hook list in {rel}")
                if remove:
                    if owned.get(event) and entry not in entries and NAME in json.dumps(entries):
                        raise ValueError(f"Custom {event} hook in {rel}. Review before uninstall.")
                    if owned.get(event) and entry in entries:
                        entries.remove(entry)
                        if not entries and owned.get("new_" + event):
                            del section[event]
                        changed = True
                elif entry not in entries:
                    if any(
                        NAME in str(h.get("command", ""))
                        for group in entries
                        for h in group.get("hooks", [])
                    ):
                        raise ValueError(f"Custom {event} hook in {rel}. Review to avoid duplicates.")
                    if event not in section:
                        owned["new_" + event] = True
                    section.setdefault(event, []).append(entry)
                    owned[event] = True
                    changed = True
        if not changed:
            return raw
        if remove and not section and owned.get("container"):
            del config[key]
        new, empty = _dump(config), not config
    if raw is None:
        owned["created"] = True
    return None if remove and empty and owned.get("created") else new


def _write(path, old, new, base=None):
    if _read(path, base) != old:
        raise ValueError(f"{path.name} changed during setup. Please retry.")
    if new is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            staged = Path(tmp.name)
            tmp.write(new)
        if old is not None:
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
        staged.replace(path)
    finally:
        if staged:
            staged.unlink(missing_ok=True)


def _manifest(root):
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(root.resolve())))).hexdigest()
    return paths.DATA_ROOT / "integrations" / (key + ".json")


def setup(root, client, remove=False, dry=False):
    manifest = _manifest(root)
    old = _read(manifest, paths.DATA_ROOT)
    records = _json(old)
    if client == "auto":
        clients = []
        for c in FILES:
            if remove:
                clients.append(c)
            elif c in ("cursor", "vscode", "gemini"):
                if (root / ("." + c)).is_dir():
                    clients.append(c)
            elif c == "opencode":
                if (root / "opencode.json").is_file() or (root / ".opencode").is_dir():
                    clients.append(c)
            elif shutil.which("agy" if c == "antigravity" else c) or (
                root / (".agents" if c == "antigravity" else "." + c)
            ).is_dir():
                clients.append(c)
        if not clients:
            raise ValueError(
                "No client detected. Specify setup claude, codex, antigravity, cursor, vscode, gemini or opencode."
            )
    else:
        clients = ["claude", "codex"] if client == "both" else [client]
    plan = []
    for c in clients:
        if c == "claude" and not remove:
            shared = _json(_read(root / ".claude/settings.json", root))
            if NAME in json.dumps(shared.get("hooks", {})):
                raise ValueError(
                    "Existing workspace-memory hook in .claude/settings.json. Review before setup."
                )
        for rel in FILES[c]:
            if remove and rel not in records:
                continue
            path = root / rel
            raw = _read(path, root)
            owned = records.get(rel, {})
            new = _edit(raw, rel, c, owned, remove, root)
            if remove or not owned:
                records.pop(rel, None)
            elif owned:
                records[rel] = owned
            if raw != new:
                plan.append((path, raw, new, root))
    changes = [str(p.relative_to(root)) for p, _, _, _ in plan]
    receipt = _dump(records) if records else None
    if old != receipt:
        plan.append((manifest, old, receipt, paths.DATA_ROOT))
    if not dry and plan:
        applied = []
        with projects.handoff_lock(manifest):
            try:
                for item in plan:
                    _write(*item)
                    applied.append(item)
                    if _read(item[0], item[3]) != item[2]:
                        raise ValueError(f"Failed to verify {item[0].name}")
            except Exception:
                for path, before, after, base in reversed(applied):
                    _write(path, after, before, base)
                raise
    return changes


def inspect(root):
    result = {"uvx": bool(shutil.which("uvx"))}
    for client, files in FILES.items():
        if client == "antigravity":
            cli_name = "agy"
        elif client == "vscode":
            cli_name = "code"
        else:
            cli_name = client
        status = {"available": bool(shutil.which(cli_name))}
        for rel in files:
            try:
                raw = _read(root / rel, root)
                if rel == ag.CONFIG:
                    route, status["scope"] = ag.registration(root)
                    status["mcp"] = route != "missing"
                    status["transport"] = route if isinstance(route, str) else "loopback-http"
                elif rel == ag.HOOKS:
                    actual = _json(raw).get(NAME, {})
                    for event, expected in ag.handlers().items():
                        status[event] = actual.get(event) == expected and actual.get("enabled", True)
                elif rel.endswith(".toml"):
                    route = ag.codex_endpoint(root)
                    if route == "disabled":
                        status.update(mcp=False, transport="disabled")
                    elif route not in ("missing", "stdio"):
                        status["mcp"] = True
                        status["transport"] = "loopback-http"
                    else:
                        status["mcp"] = route == "stdio"
                        if status["mcp"]:
                            status["transport"] = "stdio"
                elif rel == ".mcp.json":
                    entry = _json(raw).get("mcpServers", {}).get(NAME)
                    status["mcp"] = entry in (
                        MCP, dict(MCP, type="stdio"), LEGACY_MCP, dict(LEGACY_MCP, type="stdio"),
                    )
                    if status["mcp"]:
                        status["transport"] = "stdio"
                elif rel in (".cursor/mcp.json", ".gemini/settings.json"):
                    entry = _json(raw).get("mcpServers", {}).get(NAME)
                    status["mcp"] = entry in MANAGED_MCPS
                    if status["mcp"]:
                        status["transport"] = "stdio"
                elif rel == ".vscode/mcp.json":
                    entry = _json(raw).get("servers", {}).get(NAME)
                    status["mcp"] = entry in (dict(MCP, type="stdio"), dict(LEGACY_MCP, type="stdio"))
                    if status["mcp"]:
                        status["transport"] = "stdio"
                elif rel == "opencode.json":
                    mcp_section = _json(raw).get("mcp", {})
                    if not isinstance(mcp_section, dict):
                        raise TypeError("Invalid mcp in opencode.json")
                    servers = mcp_section.get("servers", {})
                    if not isinstance(servers, dict):
                        raise TypeError("Invalid mcp.servers in opencode.json")
                    entry = servers.get(NAME)
                    if entry is None and NAME in mcp_section:
                        entry = mcp_section.get(NAME)
                    status["mcp"] = entry in OPENCODE_MANAGED_MCPS
                    if status["mcp"]:
                        status["transport"] = "stdio"
                else:
                    hooks = _json(raw).get("hooks", {})
                    for event, expected in _hooks(client).items():
                        status[event] = expected in hooks.get(event, [])
            except (ValueError, OSError, TypeError, AttributeError) as exc:
                status["review"] = rel
                if str(exc).startswith("Conflicting Antigravity"):
                    status["conflict"] = str(exc)
        result[client] = status
    return result
