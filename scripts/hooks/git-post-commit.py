"""轻量 Git post-commit Hook 助手（纯标准库，永不阻塞提交）。

用法：在目标 Git 仓库的 `.git/hooks/post-commit` 中调用：
    python /path/to/dsh-rag/scripts/hooks/git-post-commit.py

作用：提交完成后快速输出 1 行 workspace-memory 新鲜度红绿灯，提醒是否需要更新交接卡。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CLI = ROOT / "src" / "cli.py"


def main() -> int:
    cwd = os.getcwd()
    env = dict(os.environ)
    env.setdefault("DSH_RAG_EMBED", "off")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(CLI), "status", "--worktree", cwd, "--plain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            env=env,
        )
        out = (proc.stdout or "").strip()
        if out:
            sys.stdout.write(out + "\n")
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
