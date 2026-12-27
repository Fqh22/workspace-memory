"""Default offline FTS5/path retrieval and env-name aliases."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
PY = sys.executable


def isolated_env(**extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DSH_RAG_", "WORKSPACE_MEMORY_"))
    }
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def probe(code: str, **extra: str) -> str:
    result = subprocess.run(
        [PY, "-c", code],
        check=False,
        env=isolated_env(**extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout.strip()


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failed
        if ok:
            print("  ✓", name)
        else:
            failed += 1
            print("  ✗", name, "->", detail)

    print("== 环境变量新旧前缀别名 ==")
    alias = probe(
        "import envcfg; print(envcfg.get('TOOL_PROFILE'))",
        WORKSPACE_MEMORY_TOOL_PROFILE="lite",
        DSH_RAG_TOOL_PROFILE="full",
    )
    check("WORKSPACE_MEMORY_* 优先于 DSH_RAG_*", alias == "lite", alias)

    legacy = probe(
        "import envcfg; print(envcfg.get('TOOL_PROFILE'))",
        DSH_RAG_TOOL_PROFILE="full",
    )
    check("仅设旧前缀 DSH_RAG_* 仍生效", legacy == "full", legacy)

    blank = probe(
        "import envcfg; print(envcfg.get('TOOL_PROFILE', 'core'))",
        WORKSPACE_MEMORY_TOOL_PROFILE="   ",
    )
    check("空白环境变量视为未设置", blank == "core", blank)

    print("\n== 默认纯本地 FTS5 与路径检索 ==")
    with tempfile.TemporaryDirectory(prefix="wm-def-") as td:
        base = Path(td)
        (base / "projects" / "app").mkdir(parents=True)
        out = json.loads(
            probe(
                "import json; from pathlib import Path; from store import Store; "
                f"base = Path({str(base)!r}); "
                "s = Store(base / 't.db'); "
                "s.remember('app', 'decision', 'Retry', 'Reuse idempotency key', meta={'paths': ['src/pay*.py']}); "
                "kw = len(s.recall('idempotency', project='app', record_usage=False)); "
                "empty = len(s.recall('nonexistentxyz', project='app', record_usage=False)); "
                "ph = len(s.recall('', project='app', path='src/pay.py', record_usage=False)); "
                "s.close(); "
                "print(json.dumps({'kw': kw, 'empty': empty, 'ph': ph}))",
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(base / "projects"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
            )
        )
        check("本地关键词命中且无关查询返回空", out["kw"] == 1 and out["empty"] == 0, str(out))
        check("本地路径护栏命中", out["ph"] == 1, str(out))

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 项失败'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
