"""OpenAI-compatible embedding client.

Vectors are off by default so retrieval stays local (SQLite FTS5 plus path
matching) with zero external API calls. When enabled with
WORKSPACE_MEMORY_EMBED=openai (or legacy DSH_RAG_EMBED=openai), the only
supported vector format is the OpenAI embeddings API:
POST {base}/embeddings with JSON {model, input} and an optional Bearer token.

⚠️ Changing model or dimensions requires rebuilding vectors with scripts/reembed.py.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import urllib.parse
from collections import OrderedDict

import envcfg
import httpx

def _t(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en


_OFF_VALUES = frozenset({"", "off", "0", "false", "none"})
_ON_VALUES = frozenset({"openai", "on", "1", "true"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_raw_backend = envcfg.get("EMBED").lower()
_config_error: str | None = None
if _raw_backend in _OFF_VALUES:
    BACKEND = "off"
elif _raw_backend in _ON_VALUES:
    BACKEND = "openai"
else:
    BACKEND = "off"
    _config_error = _t(
        f"Unsupported embedding backend '{_raw_backend}'; only OpenAI-compatible format "
        "(WORKSPACE_MEMORY_EMBED=openai) or 'off' is supported.",
        f"不支持的向量后端 '{_raw_backend}'；仅支持 OpenAI 兼容格式"
        "（设 WORKSPACE_MEMORY_EMBED=openai）或 off",
    )

OPENAI_BASE_URL = (
    envcfg.get("EMBED_BASE_URL")
    or (os.environ.get("OPENAI_BASE_URL") or "").strip()
    or "https://api.openai.com/v1"
).rstrip("/")
OPENAI_MODEL = envcfg.get("EMBED_MODEL", "text-embedding-3-small")

_RAW_DIM = envcfg.get("EMBED_DIM")
OPENAI_DIM: int | None = None
if _RAW_DIM:
    try:
        _parsed_dim = int(_RAW_DIM)
        if _parsed_dim > 0:
            OPENAI_DIM = _parsed_dim
        elif BACKEND == "openai":
            _config_error = _t(
                f"WORKSPACE_MEMORY_EMBED_DIM must be a positive integer, got: {_RAW_DIM!r}",
                f"WORKSPACE_MEMORY_EMBED_DIM 必须是正整数，收到: {_RAW_DIM!r}",
            )
    except ValueError:
        if BACKEND == "openai":
            _config_error = _t(
                f"WORKSPACE_MEMORY_EMBED_DIM must be a positive integer, got: {_RAW_DIM!r}",
                f"WORKSPACE_MEMORY_EMBED_DIM 必须是正整数，收到: {_RAW_DIM!r}",
            )

OPENAI_BATCH = 32
OPENAI_TIMEOUT = 10
OPENAI_RETRIES = 1
MAX_CHARS = 4000
CACHE_MAX = 512

if BACKEND == "off":
    DIM: int | None = 0
    MODEL_NAME = "off"
else:
    DIM = OPENAI_DIM
    MODEL_NAME = (
        f"openai/{OPENAI_MODEL}@{OPENAI_DIM}"
        if OPENAI_DIM is not None
        else f"openai/{OPENAI_MODEL}"
    )

_CACHE_LOCK = threading.Lock()
_error: str | None = _config_error
_cache: OrderedDict[str, list[float]] = OrderedDict()
_KEY: str | None = None
_client: tuple[str, httpx.Client] | None = None
_KEY_NAMES = ("WORKSPACE_MEMORY_EMBED_API_KEY", "DSH_RAG_EMBED_API_KEY", "OPENAI_API_KEY")


def _get_client() -> httpx.Client:
    global _client
    with _CACHE_LOCK:
        if _client is not None and _client[0] == OPENAI_BASE_URL and not _client[1].is_closed:
            return _client[1]
        if _client is not None:
            try:
                _client[1].close()
            except Exception:  # noqa: BLE001
                pass
        client = httpx.Client(
            timeout=OPENAI_TIMEOUT,
            trust_env=not _is_loopback_url(OPENAI_BASE_URL),
        )
        _client = (OPENAI_BASE_URL, client)
        return client


def _key(text: str) -> str:
    """Cache key for the truncated text actually sent to the provider."""
    return hashlib.sha1(text[:MAX_CHARS].encode("utf-8")).hexdigest()


def _is_loopback_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def error() -> str | None:
    with _CACHE_LOCK:
        return _error


def embeddings_url() -> str:
    if OPENAI_BASE_URL.endswith("/embeddings"):
        return OPENAI_BASE_URL
    return OPENAI_BASE_URL + "/embeddings"


def get_key() -> str | None:
    """Read the OpenAI-compatible API key; dedicated env names win over OPENAI_API_KEY."""
    global _KEY, _error
    with _CACHE_LOCK:
        if _KEY:
            return _KEY
        for name in _KEY_NAMES:
            raw = os.environ.get(name)
            if raw and raw.strip():
                _KEY = raw.strip()
                return _KEY
        if _is_loopback_url(OPENAI_BASE_URL):
            return None
        _error = _t(
            "Missing OpenAI-compatible API key "
            "(checked: WORKSPACE_MEMORY_EMBED_API_KEY, DSH_RAG_EMBED_API_KEY, OPENAI_API_KEY).",
            "找不到 OpenAI 兼容 API key"
            "（找过：WORKSPACE_MEMORY_EMBED_API_KEY、DSH_RAG_EMBED_API_KEY、OPENAI_API_KEY）",
        )
        return None


def _openai_embed(batch: list[str]) -> list[list[float]]:
    if _config_error:
        raise RuntimeError(_config_error)
    key = get_key()
    if not key and not _is_loopback_url(OPENAI_BASE_URL):
        raise RuntimeError(_error or _t("Missing API key", "缺少 key"))

    payload: dict[str, object] = {"model": OPENAI_MODEL, "input": batch}
    if OPENAI_DIM is not None:
        payload["dimensions"] = OPENAI_DIM

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    client = _get_client()
    url = embeddings_url()
    last_exc: Exception | None = None
    for attempt in range(OPENAI_RETRIES + 1):
        try:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            obj = resp.json()
            items = obj.get("data") or []
            if len(items) != len(batch):
                raise RuntimeError(_t(
                    f"Embedding count mismatch: {len(items)} != {len(batch)}",
                    f"返回条数不匹配：{len(items)} != {len(batch)}",
                ))
            items.sort(key=lambda x: x.get("index", 0))
            result = [list(map(float, it["embedding"])) for it in items]
            if OPENAI_DIM is not None and any(len(v) != OPENAI_DIM for v in result):
                bad = next(len(v) for v in result if len(v) != OPENAI_DIM)
                raise RuntimeError(_t(
                    f"Embedding dimension mismatch: expected {OPENAI_DIM}, got {bad}",
                    f"向量维度不匹配：期望 {OPENAI_DIM}，收到 {bad}",
                ))
            return result
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < OPENAI_RETRIES:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(_t(
        f"OpenAI-compatible embedding request failed: {type(last_exc).__name__}: {last_exc}",
        f"OpenAI 兼容 embedding 失败: {type(last_exc).__name__}: {last_exc}",
    ))


def embed(texts: list[str]) -> list[list[float]] | None:
    """Batch-embed texts. Failure returns None so callers can fall back to keywords."""
    global _error
    if not texts:
        return []
    if BACKEND == "off":
        return None
    if _config_error:
        with _CACHE_LOCK:
            _error = _config_error
        return None

    todo: list[tuple[str, str]] = []
    with _CACHE_LOCK:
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
                raise RuntimeError(_t("Embedding count mismatch", "向量条数不匹配"))
            with _CACHE_LOCK:
                for (k, _), v in zip(todo, vecs):
                    _cache[k] = v
                    _cache.move_to_end(k)
                while len(_cache) > CACHE_MAX:
                    _cache.popitem(last=False)
                _error = None
        except Exception as exc:  # noqa: BLE001
            with _CACHE_LOCK:
                _error = f"{type(exc).__name__}: {exc}"
            return None

    out: list[list[float]] = []
    with _CACHE_LOCK:
        for t in texts:
            k = _key(t)
            v = _cache.get(k)
            if v is None:
                return None
            _cache.move_to_end(k)
            out.append(v)
    return out


def probe() -> dict:
    """Self-check: backend config and one live call when enabled and valid."""
    info = {
        "backend": BACKEND,
        "model": MODEL_NAME,
        "dim": DIM,
        "url": embeddings_url() if BACKEND != "off" else None,
        "hasKey": bool(get_key()) if (BACKEND != "off" and not _config_error) else False,
        "sampleDim": None,
        "error": _config_error,
    }
    if BACKEND == "off" or _config_error:
        return info
    vecs = embed([_t("connectivity check", "连通性自检")])
    if vecs:
        info["sampleDim"] = len(vecs[0])
    else:
        info["error"] = _error
    return info
