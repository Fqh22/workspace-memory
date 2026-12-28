"""Run the offline self-test matrix used by CI.

Usage:
    python -B scripts/run_selftests.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PYTHON_SCRIPTS = (
    "scripts/check_imports.py",
    "scripts/selftests/selftest_defaults.py",
    "scripts/selftests/selftest_mainstream.py",
    "scripts/selftests/selftest_ecosystem.py",
    "scripts/selftests/selftest_replay.py",
    "scripts/selftests/selftest_pack.py",
    "scripts/selftests/selftest_v5.py",
    "scripts/selftests/selftest_v6.py",
    "scripts/selftests/selftest_store.py",
    "scripts/selftests/selftest_update.py",
    "scripts/selftests/selftest_projects.py",
    "scripts/selftests/selftest_collab.py",
    "scripts/selftests/selftest_v1.py",
    "scripts/selftests/selftest_hooks.py",
    "scripts/selftests/selftest_onboarding.py",
    "scripts/selftests/selftest_antigravity.py",
    "scripts/selftests/selftest_v121.py",
    "scripts/selftests/selftest_scenarios.py",
    "scripts/selftests/selftest_experience.py",
    "scripts/selftests/selftest_v141.py",
    "scripts/selftests/selftest_reliability.py",
    "scripts/selftests/selftest_mcp.py",
    "scripts/selftests/selftest_http.py",
)


def run(cmd: list[str], env: dict[str, str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def main() -> int:
    # Caller settings can override legacy DSH_RAG_* fixtures. Drop both
    # namespaces before any test imports the store or resolves a project.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("WORKSPACE_MEMORY_", "DSH_RAG_", "RAG_"))}
    env.setdefault("PYTHONIOENCODING", "utf-8")

    tmp_parent = ROOT / "build" / "selftest-tmp"
    tmp_parent.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    with tempfile.TemporaryDirectory(dir=tmp_parent, prefix="run-") as tmp_dir:
        env["TEMP"] = tmp_dir
        env["TMP"] = tmp_dir
        env["TMPDIR"] = tmp_dir
        for script in PYTHON_SCRIPTS:
            home = Path(tmp_dir) / Path(script).stem
            home.mkdir()
            env.update(
                HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                DSH_RAG_DATA=str(home / "data"), DSH_RAG_DB=str(home / "data/memory.db"),
                DSH_RAG_PROJECTS_ROOT=str(home / "projects"), DSH_RAG_HANDOFFS_ROOT=str(home / "handoffs"),
            )
            run([python, "-B", script], env)

    print("\n全部离线自测通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
