"""OpenAI-compatible embedding client.

The only vector format is the OpenAI embeddings API:
POST {base}/embeddings with JSON {model, input} and a Bearer token.
Set WORKSPACE_MEMORY_EMBED=off or DSH_RAG_EMBED=off to disable vectors and
keep retrieval on local FTS5 plus path matching.

⚠️ Changing model or dimensions requires rebuilding vectors with scripts/reembed.py.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from collections import OrderedDict

import envcfg

BACKEND = "off" if envcfg.get("EMBED").lower() == "off" else "openai"

OPENAI_BASE_URL = (
    envcfg.get("EMBED_BASE_URL")
    or (os.environ.get("OPENAI_BASE_URL") or "").strip()
    or "https://api.openai.com/v1"
).rstrip("/")
OPENAI_MODEL = envcfg.get("EMBED_MODEL", "text-embedding-3-small")
OPENAI_DIM = int(envcfg.get("EMBED_DIM", "1536"))
OPENAI_BATCH = 32
OPENAI_TIMEOUT = 10
OPENAI_RETRIES = 1
MAX_CHARS = 4000
CACHE_MAX = 512

if BACKEND == "off":
    DIM = 0
    MODEL_NAME = "off"
else:
    DIM = OPENAI_DIM
    MODEL_NAME = f"openai/{OPENAI_MODEL}@{OPENAI_DIM}"

_error: str | None = None
_cache: OrderedDict[str, list[float]] = OrderedDict()
_KEY: str | None = None
_KEY_NAMES = ("OPENAI_API_KEY", "WORKSPACE_MEMORY_EMBED_API_KEY", "DSH_RAG_EMBED_API_KEY")


def _key(text: str) -> str:
    """Cache key for the truncated text actually sent to the provider."""
    return hashlib.sha1(text[:MAX_CHARS].encode("utf-8")).hexdigest()


def error() -> str | None:
    return _error


def embeddings_url() -> str:
    if OPENAI_BASE_URL.endswith("/embeddings"):
        return OPENAI_BASE_URL
    return OPENAI_BASE_URL + "/embeddings"


def get_key() -> str | None:
    """Read the OpenAI-compatible API key from the environment."""
    global _KEY, _error
    if _KEY:
        return _KEY
    for name in _KEY_NAMES:
        raw = os.environ.get(name)
        if raw and raw.strip():
            _KEY = raw.strip()
            return _KEY
    current = envcfg.get("EMBED_API_KEY")
    if current:
        _KEY = current
        return _KEY
    _error = "找不到 OpenAI 兼容 API key（找过：OPENAI_API_KEY、WORKSPACE_MEMORY_EMBED_API_KEY）"
    return None


def _openai_embed(batch: list[str]) -> list[list[float]]:
    key = get_key()
    if not key:
        raise RuntimeError(_error or "缺少 key")

    payload: dict[str, object] = {"model": OPENAI_MODEL, "input": batch}
    if envcfg.get("EMBED_DIM"):
        payload["dimensions"] = OPENAI_DIM

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        embeddings_url(),
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )

    last_exc: Exception | None = None
    for attempt in range(OPENAI_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=OPENAI_TIMEOUT) as resp:
                obj = json.loads(resp.read().decode("utf-8"))
            items = obj.get("data") or []
            if len(items) != len(batch):
                raise RuntimeError(f"返回条数不匹配：{len(items)} != {len(batch)}")
            items.sort(key=lambda x: x.get("index", 0))
            return [list(map(float, it["embedding"])) for it in items]
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < OPENAI_RETRIES:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"OpenAI 兼容 embedding 失败: {type(last_exc).__name__}: {last_exc}")


def embed(texts: list[str]) -> list[list[float]] | None:
    """Batch-embed texts. Failure returns None so callers can fall back to keywords."""
    global _error
    if not texts:
        return []
    if BACKEND == "off":
        return None

    todo: list[tuple[str, str]] = []
    for t in texts:
        k = _key(t)
        if k not in _cache:
            todo.append((k, t))

    if todo:
        try:
            payload = [t[:MAX_CHARS] for _, t in todo]
            vecs: list[list[float]] = []
            for i in range(0, len(payload), OPENAI_BATCH):
                vecs.extend(_openai_embed(payload[i : i + OPENAI_BATCH]))
            if len(vecs) != len(payload):
                raise RuntimeError("向量条数不匹配")
            for (k, _), v in zip(todo, vecs):
                _cache[k] = v
                _cache.move_to_end(k)
            while len(_cache) > CACHE_MAX:
                _cache.popitem(last=False)
            _error = None
        except Exception as exc:  # noqa: BLE001
            _error = f"{type(exc).__name__}: {exc}"
            return None

    out: list[list[float]] = []
    for t in texts:
        k = _key(t)
        v = _cache.get(k)
        if v is None:
            return None
        _cache.move_to_end(k)
        out.append(v)
    return out


def probe() -> dict:
    """Self-check: backend config and one live call."""
    info = {
        "backend": BACKEND,
        "model": MODEL_NAME,
        "dim": DIM,
        "hasKey": bool(get_key()),
        "sampleDim": None,
        "error": None,
    }
    vecs = embed(["连通性自检"])
    if vecs:
        info["sampleDim"] = len(vecs[0])
    else:
        info["error"] = _error
    return info
