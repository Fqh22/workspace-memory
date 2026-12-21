"""Console entry points. Keep uvx state independent of the disposable tool cache."""
import hashlib
import os
import sys
from pathlib import Path

import envcfg


def _set_default(suffix: str, value: str) -> str:
    resolved = envcfg.get(suffix) or value
    os.environ[envcfg.CURRENT_PREFIX + suffix] = resolved
    os.environ[envcfg.LEGACY_PREFIX + suffix] = resolved
    return resolved


def _configure():
    envcfg.apply_aliases()
    cwd = Path.cwd()
    project = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    parent = _set_default("PROJECTS_ROOT", str(project.parent))
    key = hashlib.sha256(os.fsencode(os.path.normcase(Path(parent).resolve()))).hexdigest()[:16]
    data = _set_default("DATA", str(Path.home() / ".workspace-memory" / key))
    _set_default("HANDOFFS_ROOT", str(Path(data) / "handoffs"))
    _set_default("EMBED", "off")
    _set_default("SAVE_LAST_PACK", "0")
    _set_default("DOCTOR_DSH", "0")


def serve():
    if sys.argv[1:] in (["--help"], ["-h"], ["--version"]):
        import argparse
        from mcp_schemas import SERVER_VERSION

        parser = argparse.ArgumentParser(description="Serve Workspace Memory over MCP on stdio.")
        parser.add_argument("--http", metavar="HOST:PORT", help="Listen on a local endpoint, e.g. 127.0.0.1:8765")
        parser.add_argument("--version", action="version", version=f"workspace-memory {SERVER_VERSION}")
        parser.parse_args()
    _configure()
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n")
    import server

    return server.main()


def main():
    if sys.argv[1:] == ["--lite"]:
        os.environ["DSH_RAG_TOOL_PROFILE"] = "lite"
        os.environ["WORKSPACE_MEMORY_TOOL_PROFILE"] = "lite"
        return serve()
    if len(sys.argv) == 1:
        print("Workspace Memory | MCP on stdio | Ctrl+C to stop | --help for CLI", file=sys.stderr)
        return serve()
    _configure()
    import cli

    return cli.main()
