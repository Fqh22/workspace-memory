"""Default offline retrieval, OpenAI-compatible embeddings and env-name aliases."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
from transport_http import LocalThreadingHTTPServer  # noqa: E402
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
    requests = 0

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        _EmbedHandler.requests += 1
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

    print("== 默认离线与环境变量别名 ==")
    default_out = probe(
        "import json, embed; print(json.dumps({"
        "'backend': embed.BACKEND, 'model': embed.MODEL_NAME, "
        "'vec': embed.embed(['x']), 'err': embed.error()}))"
    )
    default_info = json.loads(default_out)
    check(
        "未设置时默认关闭向量",
        default_info == {"backend": "off", "model": "off", "vec": None, "err": None},
        default_out,
    )

    for val in ("off", "false", "0"):
        off_out = probe(
            "import embed; print(embed.BACKEND, embed.error())",
            WORKSPACE_MEMORY_EMBED=val,
        )
        check(f"WORKSPACE_MEMORY_EMBED={val} 保持关闭", off_out == "off None", off_out)

    for val in ("local", "zhipu"):
        bad_out = probe(
            "import json, embed; print(json.dumps({"
            "'backend': embed.BACKEND, 'err': embed.error(), "
            "'vec': embed.embed(['x']), 'probe': embed.probe()}))",
            WORKSPACE_MEMORY_EMBED=val,
        )
        bad_info = json.loads(bad_out)
        err = bad_info["err"] or ""
        check(
            f"无效取值 {val} 关闭并给出提示",
            bad_info["backend"] == "off"
            and bad_info["vec"] is None
            and ("不支持" in err or "openai" in err)
            and bad_info["probe"]["error"] == err,
            bad_out,
        )

    new_wins_off = probe(
        "import embed; print(embed.BACKEND)",
        WORKSPACE_MEMORY_EMBED="off",
        DSH_RAG_EMBED="openai",
    )
    check("新名 off 优先于旧名 openai", new_wins_off == "off", new_wins_off)

    new_wins_on = probe(
        "import embed; print(embed.BACKEND)",
        WORKSPACE_MEMORY_EMBED="openai",
        DSH_RAG_EMBED="off",
    )
    check("新名 openai 优先于旧名 off", new_wins_on == "openai", new_wins_on)

    cfg_default = json.loads(
        probe(
            "import json, os, workspace_memory as wm; wm._configure(); "
            "print(json.dumps({k: os.environ.get(k) for k in ("
            "'WORKSPACE_MEMORY_EMBED', 'DSH_RAG_EMBED')}))"
        )
    )
    check(
        "_configure 默认写入双前缀 off",
        cfg_default == {"WORKSPACE_MEMORY_EMBED": "off", "DSH_RAG_EMBED": "off"},
        str(cfg_default),
    )

    cfg_legacy_embed = json.loads(
        probe(
            "import json, os, workspace_memory as wm; wm._configure(); "
            "print(json.dumps({k: os.environ.get(k) for k in ("
            "'WORKSPACE_MEMORY_EMBED', 'DSH_RAG_EMBED')}))",
            DSH_RAG_EMBED="openai",
        )
    )
    check(
        "_configure 不覆盖旧变量 DSH_RAG_EMBED=openai",
        cfg_legacy_embed == {"WORKSPACE_MEMORY_EMBED": "openai", "DSH_RAG_EMBED": "openai"},
        str(cfg_legacy_embed),
    )

    cfg_legacy_pack = json.loads(
        probe(
            "import json, os, workspace_memory as wm; wm._configure(); "
            "print(json.dumps({k: os.environ.get(k) for k in ("
            "'WORKSPACE_MEMORY_SAVE_LAST_PACK', 'DSH_RAG_SAVE_LAST_PACK')}))",
            DSH_RAG_SAVE_LAST_PACK="1",
        )
    )
    check(
        "_configure 不覆盖旧变量 DSH_RAG_SAVE_LAST_PACK=1",
        cfg_legacy_pack == {"WORKSPACE_MEMORY_SAVE_LAST_PACK": "1", "DSH_RAG_SAVE_LAST_PACK": "1"},
        str(cfg_legacy_pack),
    )

    print("\n== OpenAI 兼容协议、Key 优先级与维度 ==")
    server = LocalThreadingHTTPServer(("127.0.0.1", 0), _EmbedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"

        _EmbedHandler.last_body = None
        _EmbedHandler.last_auth = ""
        key_out = json.loads(
            probe(
                "import json, embed; vecs = embed.embed(['alpha', 'beta']); "
                "print(json.dumps({'dim': embed.DIM, 'model': embed.MODEL_NAME, 'vecs': vecs}))",
                WORKSPACE_MEMORY_EMBED="openai",
                WORKSPACE_MEMORY_EMBED_BASE_URL=base,
                WORKSPACE_MEMORY_EMBED_MODEL="custom-embed",
                OPENAI_API_KEY="global-key",
                WORKSPACE_MEMORY_EMBED_API_KEY="dedicated-key",
            )
        )
        body = _EmbedHandler.last_body or {}
        check("专属 API Key 优先于全局 OPENAI_API_KEY", _EmbedHandler.last_auth == "Bearer dedicated-key", _EmbedHandler.last_auth)
        check(
            "未设 EMBED_DIM 时不打假维度标签且不传 dimensions",
            key_out["dim"] is None
            and key_out["model"] == "openai/custom-embed"
            and "dimensions" not in body
            and len(key_out["vecs"][0]) == 3,
            f"out={key_out} body={body}",
        )
        check(
            "请求体是 OpenAI embeddings 格式",
            body.get("model") == "custom-embed" and body.get("input") == ["alpha", "beta"],
            str(body),
        )

        _EmbedHandler.last_body = None
        dim_out = json.loads(
            probe(
                "import json, embed; vecs = embed.embed(['gamma']); "
                "print(json.dumps({'dim': embed.DIM, 'model': embed.MODEL_NAME, 'vecs': vecs}))",
                WORKSPACE_MEMORY_EMBED="openai",
                WORKSPACE_MEMORY_EMBED_BASE_URL=base,
                WORKSPACE_MEMORY_EMBED_MODEL="custom-embed",
                WORKSPACE_MEMORY_EMBED_DIM="3",
                WORKSPACE_MEMORY_EMBED_API_KEY="k",
            )
        )
        dim_body = _EmbedHandler.last_body or {}
        check(
            "显式 EMBED_DIM=3 时标记 @3 并发送 dimensions",
            dim_out["dim"] == 3
            and dim_out["model"] == "openai/custom-embed@3"
            and dim_body.get("dimensions") == 3
            and len(dim_out["vecs"][0]) == 3,
            f"out={dim_out} body={dim_body}",
        )

        bad_dim = json.loads(
            probe(
                "import json, embed; print(json.dumps({'vec': embed.embed(['a']), 'err': embed.error()}))",
                WORKSPACE_MEMORY_EMBED="openai",
                WORKSPACE_MEMORY_EMBED_BASE_URL=base,
                WORKSPACE_MEMORY_EMBED_DIM="abc",
                WORKSPACE_MEMORY_EMBED_API_KEY="k",
            )
        )
        check(
            "非法 EMBED_DIM 不在 import 报错且返回 None",
            bad_dim["vec"] is None and bool(bad_dim["err"]),
            str(bad_dim),
        )

        _EmbedHandler.last_auth = "sentinel"
        loopback_out = json.loads(
            probe(
                "import json, embed; vecs = embed.embed(['local-test']); "
                "print(json.dumps({'vecs': vecs, 'err': embed.error()}))",
                WORKSPACE_MEMORY_EMBED="openai",
                WORKSPACE_MEMORY_EMBED_BASE_URL=base,
                WORKSPACE_MEMORY_EMBED_MODEL="ollama-embed",
            )
        )
        check(
            "回环地址支持免 Key 且不发 Authorization",
            loopback_out["err"] is None
            and loopback_out["vecs"] is not None
            and _EmbedHandler.last_auth == "",
            f"out={loopback_out} auth={_EmbedHandler.last_auth!r}",
        )
    finally:
        server.shutdown()
        server.server_close()

    remote_nokey = json.loads(
        probe(
            "import json, embed; print(json.dumps({'vec': embed.embed(['x']), 'err': embed.error()}))",
            WORKSPACE_MEMORY_EMBED="openai",
            WORKSPACE_MEMORY_EMBED_BASE_URL="https://example.invalid/v1",
        )
    )
    check(
        "非回环地址缺 Key 不发请求并提示缺 key",
        remote_nokey["vec"] is None and "key" in (remote_nokey["err"] or "").lower(),
        str(remote_nokey),
    )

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

        mixed_db = str(Path(tmp) / "mixed.db")
        mixed_out = json.loads(
            probe(
                "import json, embed; from store import Store; "
                "s = Store(); "
                "m2, _ = s.remember('proj', 'fact', 'twodim', 'alpha'); "
                "m3, _ = s.remember('proj', 'fact', 'threedim', 'beta'); "
                "s.add_vector(m2, [1.0, 0.0], 'openai/custom-embed'); "
                "s.add_vector(m3, [0.0, 1.0, 0.0], 'openai/custom-embed'); "
                "embed.embed = lambda texts: [[0.0, 1.0, 0.0] for _ in texts]; "
                "hits = [m.id for m in s.recall('nomatchword', project='proj', limit=3)]; "
                "s._conn.close(); "
                "print(json.dumps({'m3': m3, 'hits': hits}))",
                WORKSPACE_MEMORY_EMBED="openai",
                WORKSPACE_MEMORY_EMBED_MODEL="custom-embed",
                WORKSPACE_MEMORY_DB=mixed_db,
                WORKSPACE_MEMORY_DATA=str(Path(tmp) / "mixed-data"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(Path(tmp) / "mixed-projects"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(Path(tmp) / "mixed-cards"),
            )
        )
        check(
            "store_search 混维向量不崩溃且命中匹配维度记录",
            mixed_out["hits"] == [mixed_out["m3"]],
            str(mixed_out),
        )

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 失败'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
