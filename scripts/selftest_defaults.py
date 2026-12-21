"""Default embed backend and environment-name aliases."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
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
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=isolated_env(**extra),
        timeout=15,
    )
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout or f"exit {result.returncode}")
    return result.stdout.strip()


def main() -> int:
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal failed
        if cond:
            print("  ✓", name)
        else:
            failed += 1
            print("  ✗", name, detail)

    print("== 默认离线与环境变量别名 ==")
    backend = probe("import embed; print(embed.BACKEND); print(embed.MODEL_NAME)")
    check("源码默认关闭向量后端", backend.splitlines() == ["off", "off"], backend)

    zhipu = probe(
        "import embed; print(embed.BACKEND); print(embed.MODEL_NAME)",
        DSH_RAG_EMBED="zhipu",
    )
    check("旧名仍可打开智谱后端", zhipu.splitlines()[0] == "zhipu", zhipu)

    current = probe(
        "import embed; print(embed.BACKEND)",
        WORKSPACE_MEMORY_EMBED="local",
        DSH_RAG_EMBED="zhipu",
    )
    check("新名优先于旧名", current == "local", current)

    with tempfile.TemporaryDirectory(prefix="wm-env-") as tmp:
        data = str(Path(tmp) / "alias-data")
        resolved = probe(
            "import paths; print(paths.DATA_ROOT)",
            WORKSPACE_MEMORY_DATA=data,
        )
        check("新名可指定数据目录", Path(resolved) == Path(data), resolved)

        token = probe(
            "import transport_http; print(transport_http.configured_token())",
            WORKSPACE_MEMORY_TOKEN="alias-token",
        )
        check("新名可设置 HTTP 令牌", token == "alias-token", token)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 失败'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
