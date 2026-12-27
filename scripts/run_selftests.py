"""Run the offline self-test matrix used by CI.

Usage:
    python -B scripts/run_selftests.py
    python -B scripts/run_selftests.py --plugin
"""
from __future__ import annotations

import argparse
import os
import shutil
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
    "scripts/selftests/selftest_contracts.py",
    "scripts/selftests/selftest_session_source.py",
    "scripts/selftests/selftest_session_markdown.py",
    "scripts/selftests/selftest_repository.py",
    "scripts/selftests/selftest_cleanup_rules.py",
    "scripts/selftests/selftest_doctor_inject.py",
    "scripts/selftests/selftest_replay.py",
    "scripts/selftests/selftest_pack.py",
    "scripts/selftests/selftest_srcdigest.py",
    "scripts/selftests/selftest_v5.py",
    "scripts/selftests/selftest_v6.py",
    "scripts/selftests/selftest_store.py",
    "scripts/selftests/selftest_update.py",
    "scripts/selftests/selftest_archive.py",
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
    parser = argparse.ArgumentParser(description="Run offline Workspace Memory self-tests.")
    parser.add_argument("--plugin", action="store_true", help="Also run the Node plugin self-test")
    args = parser.parse_args()

    env = os.environ.copy()
    env["DSH_RAG_EMBED"] = "off"
    env["WORKSPACE_MEMORY_EMBED"] = "off"
    env.setdefault("PYTHONIOENCODING", "utf-8")

    tmp_parent = ROOT / "build" / "selftest-tmp"
    tmp_parent.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    with tempfile.TemporaryDirectory(dir=tmp_parent, prefix="run-") as tmp_dir:
        env["TEMP"] = tmp_dir
        env["TMP"] = tmp_dir
        env["TMPDIR"] = tmp_dir
        for script in PYTHON_SCRIPTS:
            run([python, "-B", script], env)

        if args.plugin:
            node = shutil.which("node")
            if not node:
                print("node is required for --plugin", file=sys.stderr)
                return 1
            run([node, "scripts/selftest_plugin.mjs"], env)

    print("\n全部离线自测通过")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
