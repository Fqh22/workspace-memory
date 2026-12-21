"""Default OpenAI-compatible embed backend and environment-name aliases."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PY = sys.executable


def isolated_env(**extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DSH_RAG_", "WORKSPACE_MEMORY_", "OPENAI_"))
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


class _EmbedHandler(BaseHTTPRequestHandler):
    last_body: dict | None = None
    last_auth = ""

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        _EmbedHandler.last_auth = self.headers.get("Authorization") or ""
        _EmbedHandler.last_body = json.loads(raw.decode("utf-8"))
        texts = _EmbedHandler.last_body.get("input") or []
        data = [
            {"object": "embedding", "index": i, "embedding": [float(i + 1), 0.5, 0.25]}
            for i, _ in enumerate(texts)
        ]
        payload = json.dumps({"object": "list", "data": data}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> int:
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal failed
        if cond:
            print("  ✓", name)
        else:
            failed += 1
            print("  ✗", name, detail)

    print("== OpenAI 兼容默认与环境变量别名 ==")
    backend = probe("import embed; print(embed.BACKEND); print(embed.MODEL_NAME)")
    check(
        "未设置时默认 OpenAI 兼容后端",
        backend.splitlines()[0] == "openai" and backend.splitlines()[1].startswith("openai/"),
        backend,
    )

    off = probe("import embed; print(embed.BACKEND); print(embed.embed(['x']))", WORKSPACE_MEMORY_EMBED="off")
    check("off 仍可关闭向量", off.splitlines() == ["off", "None"], off)

    leftover = probe("import embed; print(embed.BACKEND)", WORKSPACE_MEMORY_EMBED="local")
    check("非 off 取值一律走 OpenAI 兼容", leftover == "openai", leftover)

    current = probe(
        "import embed; print(embed.BACKEND)",
        WORKSPACE_MEMORY_EMBED="off",
        DSH_RAG_EMBED="openai",
    )
    check("新名优先于旧名", current == "off", current)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        vectors = probe(
            "import embed; print(embed.embed(['alpha', 'beta']))",
            WORKSPACE_MEMORY_EMBED="openai",
            WORKSPACE_MEMORY_EMBED_BASE_URL=base,
            OPENAI_API_KEY="test-key",
            WORKSPACE_MEMORY_EMBED_MODEL="text-embedding-3-small",
        )
        check("OpenAI 兼容接口返回向量", "1.0" in vectors and "2.0" in vectors, vectors)
        check("请求使用 Bearer 与 embeddings 路径", _EmbedHandler.last_auth == "Bearer test-key", _EmbedHandler.last_auth)
        body = _EmbedHandler.last_body or {}
        check("请求体是 OpenAI embeddings 格式", body.get("model") == "text-embedding-3-small" and body.get("input") == ["alpha", "beta"], str(body))
    finally:
        server.shutdown()
        server.server_close()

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
