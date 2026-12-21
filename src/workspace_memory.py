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


def _data_anchor(project: Path) -> Path:
    """Resolve the parent directory of the main repository for linked git worktrees."""
    dot_git = project / ".git"
    if dot_git.is_file():
        try:
            first = dot_git.read_text(encoding="utf-8-sig").splitlines()[0].strip()
            if first.startswith("gitdir:"):
                raw = first.split(":", 1)[1].strip()
                gitdir = Path(raw)
                if not gitdir.is_absolute():
                    gitdir = project / gitdir
                gitdir = gitdir.resolve()
                if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    return gitdir.parent.parent.parent.parent
        except (OSError, IndexError, ValueError, RuntimeError):
            pass
    return project.parent


def _configure():
    envcfg.apply_aliases()
    cwd = Path.cwd()
    project = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    explicit_root = envcfg.get("PROJECTS_ROOT")
    parent = _set_default("PROJECTS_ROOT", str(project.parent))
    anchor = Path(parent) if explicit_root else _data_anchor(project)
    key = hashlib.sha256(os.fsencode(os.path.normcase(anchor.resolve()))).hexdigest()[:16]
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
