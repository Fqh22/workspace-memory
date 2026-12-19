"""Console entry points. Keep uvx state independent of the disposable tool cache."""
import hashlib
import os
import sys
from pathlib import Path


def _configure():
    cwd = Path.cwd()
    project = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    parent = os.environ.setdefault("DSH_RAG_PROJECTS_ROOT", str(project.parent))
    key = hashlib.sha256(os.fsencode(os.path.normcase(Path(parent).resolve()))).hexdigest()[:16]
    data = os.environ.setdefault("DSH_RAG_DATA", str(Path.home() / ".workspace-memory" / key))
    os.environ.setdefault("DSH_RAG_HANDOFFS_ROOT", str(Path(data) / "handoffs"))
    os.environ.setdefault("DSH_RAG_EMBED", "off")
    os.environ.setdefault("DSH_RAG_DOCTOR_DSH", "0")


def serve():
    _configure()
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n")
    import server

    return server.main()


def main():
    if len(sys.argv) == 1:
        print("Workspace Memory | MCP on stdio | Ctrl+C to stop | --help for CLI", file=sys.stderr)
        return serve()
    _configure()
    import cli

    return cli.main()
