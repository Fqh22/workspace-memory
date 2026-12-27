"""Starlette + uvicorn ASGI Streamable HTTP app builder."""
from __future__ import annotations

import json
import traceback
from contextlib import asynccontextmanager
from typing import Any, Callable

from .guard import (
    CONN_TIMEOUT_SEC,
    MAX_BODY_BYTES,
    _is_quiet_probe,
    _make_session_store,
    _wants_sse_only,
    evaluate_request,
    sanitize_protocol_version,
    strict_sessions_enabled,
)


def build_asgi_app(
    host: str,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
    port: int | None = None,
) -> Any:
    """Build a Starlette ASGI app exposing POST/DELETE/GET /mcp, GET /healthz, OPTIONS."""
    import anyio
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Route

    _new_session, _touch_session, _drop_session = _make_session_store()

    def _protocol_headers(headers: Any, resp: Any = None) -> dict[str, str]:
        ver = (headers.get("mcp-protocol-version") or "").strip()
        if not ver and isinstance(resp, dict):
            res = resp.get("result")
            if isinstance(res, dict) and isinstance(res.get("protocolVersion"), str):
                ver = res["protocolVersion"].strip()
        return {"MCP-Protocol-Version": sanitize_protocol_version(ver)}

    def _json_resp(
        status: int,
        obj: Any,
        *,
        extra: dict[str, str] | None = None,
        close: bool = False,
    ) -> Response:
        hdrs = dict(extra or {})
        if close:
            hdrs["Connection"] = "close"
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return Response(
            content=body,
            status_code=status,
            media_type="application/json; charset=utf-8",
            headers=hdrs,
        )

    def _sse_resp(obj: Any, *, extra: dict[str, str] | None = None) -> Response:
        data = json.dumps(obj, ensure_ascii=False)
        body = f"event: message\ndata: {data}\n\n".encode("utf-8")
        hdrs = {"Cache-Control": "no-cache", **(extra or {})}
        return Response(
            content=body,
            status_code=200,
            media_type="text/event-stream; charset=utf-8",
            headers=hdrs,
        )

    def _log_access(method: str, path: str, status: int) -> None:
        line = f'"{method} {path} HTTP/1.1" {status} -'
        if not _is_quiet_probe(line):
            log_fn("http " + line)

    async def handle_all(request: Request) -> Response:
        method = request.method.upper()
        path = request.url.path or "/"
        bare = path.rstrip("/")
        client_host = request.client.host if request.client else ""
        reason = evaluate_request(
            method=method,
            path=path,
            host_header=request.headers.get("host"),
            origin=request.headers.get("origin"),
            sec_fetch_site=request.headers.get("sec-fetch-site"),
            content_type=request.headers.get("content-type"),
            authorization=request.headers.get("authorization"),
            client_host=client_host,
            bind_host=host,
        )
        if reason is not None:
            log_fn(f"http forbidden {method} {path} ({reason})")
            if reason == "auth":
                return _json_resp(
                    401,
                    {"ok": False, "error": "unauthorized"},
                    extra={"WWW-Authenticate": "Bearer"},
                    close=True,
                )
            return _json_resp(403, {"ok": False, "error": "forbidden"}, close=True)

        if method == "OPTIONS":
            _log_access(method, path, 204)
            return Response(status_code=204, headers={"Allow": "GET, POST, DELETE, OPTIONS"})

        if method == "DELETE":
            if bare not in ("/mcp", ""):
                _log_access(method, path, 404)
                return _json_resp(404, {"ok": False, "error": "not found"})
            req_sid = (request.headers.get("mcp-session-id") or "").strip()
            if strict_sessions_enabled() and req_sid and not _drop_session(req_sid):
                _log_access(method, path, 404)
                return _json_resp(
                    404,
                    {"ok": False, "error": "session not found"},
                    extra=_protocol_headers(request.headers),
                )
            _log_access(method, path, 200)
            return _json_resp(200, {"ok": True}, extra=_protocol_headers(request.headers))

        if method == "GET":
            if bare == "/healthz":
                payload = await anyio.to_thread.run_sync(health_fn)
                _log_access(method, path, 200)
                return _json_resp(200, payload)
            if bare == "/mcp":
                _log_access(method, path, 405)
                return Response(
                    status_code=405,
                    headers={
                        "Allow": "POST, DELETE, OPTIONS",
                        "MCP-Protocol-Version": _protocol_headers(request.headers)["MCP-Protocol-Version"],
                    },
                )
            _log_access(method, path, 404)
            return _json_resp(404, {"ok": False, "error": "not found"})

        if method != "POST":
            _log_access(method, path, 405)
            return Response(
                status_code=405,
                headers={"Allow": "GET, POST, DELETE, OPTIONS"},
            )

        if bare not in ("/mcp", ""):
            _log_access(method, path, 404)
            return _json_resp(404, {"ok": False, "error": "not found"}, close=True)

        cl_header = request.headers.get("content-length")
        if cl_header is not None and cl_header.strip():
            try:
                n = int(cl_header.strip())
            except ValueError:
                _log_access(method, path, 400)
                return _json_resp(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}},
                    close=True,
                )
            if n < 0:
                _log_access(method, path, 400)
                return _json_resp(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}},
                    close=True,
                )
            if n > MAX_BODY_BYTES:
                _log_access(method, path, 413)
                return _json_resp(
                    413,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request body too large"}},
                    close=True,
                )

        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                _log_access(method, path, 413)
                return _json_resp(
                    413,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request body too large"}},
                    close=True,
                )
            chunks.append(chunk)
        raw = b"".join(chunks)

        try:
            req = json.loads(raw or b"null")
        except json.JSONDecodeError:
            _log_access(method, path, 400)
            return _json_resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})

        if not isinstance(req, (dict, list)):
            _log_access(method, path, 400)
            return _json_resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})
        if isinstance(req, list) and (not req or not all(isinstance(x, dict) for x in req)):
            _log_access(method, path, 400)
            return _json_resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})

        try:
            strict_sessions = strict_sessions_enabled()
            req_sid = (request.headers.get("mcp-session-id") or "").strip()
            has_init = (
                any(x.get("method") == "initialize" for x in req)
                if isinstance(req, list)
                else req.get("method") == "initialize"
            )
            batch_has_non_init = isinstance(req, list) and any(x.get("method") != "initialize" for x in req)
            if strict_sessions and req_sid and (not has_init or batch_has_non_init) and not _touch_session(req_sid):
                log_fn("http session not found (client should re-initialize)")
                err_id = req.get("id") if isinstance(req, dict) else None
                _log_access(method, path, 404)
                return _json_resp(
                    404,
                    {"jsonrpc": "2.0", "id": err_id, "error": {"code": -32001, "message": "Session not found"}},
                    extra=_protocol_headers(request.headers),
                )

            use_sse = _wants_sse_only(request.headers.get("accept"))
            if isinstance(req, list):
                out = await anyio.to_thread.run_sync(
                    lambda: [r for r in (dispatch_fn(x) for x in req) if r is not None]
                )
                extra = _protocol_headers(request.headers, out[0] if out else None)
                if strict_sessions:
                    if any(isinstance(r, dict) and "result" in r and isinstance(r["result"], dict) and "protocolVersion" in r["result"] for r in out):
                        extra["Mcp-Session-Id"] = _new_session()
                    elif req_sid:
                        extra["Mcp-Session-Id"] = req_sid
                if out:
                    _log_access(method, path, 200)
                    return _sse_resp(out, extra=extra) if use_sse else _json_resp(200, out, extra=extra)
                _log_access(method, path, 202)
                return Response(status_code=202, headers=extra)

            resp = await anyio.to_thread.run_sync(dispatch_fn, req)
            extra = _protocol_headers(request.headers, resp)
            if strict_sessions:
                if req.get("method") == "initialize" and isinstance(resp, dict) and "result" in resp:
                    extra["Mcp-Session-Id"] = _new_session()
                elif req_sid:
                    extra["Mcp-Session-Id"] = req_sid
            if resp is None:
                _log_access(method, path, 202)
                return Response(status_code=202, headers=extra)
            _log_access(method, path, 200)
            return _sse_resp(resp, extra=extra) if use_sse else _json_resp(200, resp, extra=extra)
        except Exception as exc:  # noqa: BLE001
            log_fn(traceback.format_exc())
            _log_access(method, path, 500)
            return _json_resp(500, {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": str(exc)}})

    @asynccontextmanager
    async def lifespan(_app: Any):
        if port is not None:
            log_fn(f"http ready on http://{host}:{port}/mcp")
        yield

    methods = ["GET", "POST", "DELETE", "OPTIONS", "HEAD"]
    return Starlette(
        routes=[
            Route("/", handle_all, methods=methods),
            Route("/{path:path}", handle_all, methods=methods),
        ],
        lifespan=lifespan,
    )


def serve_uvicorn(
    host: str,
    port: int,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> None:
    import uvicorn

    app = build_asgi_app(
        host,
        port=port,
        dispatch_fn=dispatch_fn,
        health_fn=health_fn,
        log_fn=log_fn,
    )
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        timeout_keep_alive=int(CONN_TIMEOUT_SEC),
        http="h11",
    )
    uvicorn.Server(config).run()


def serve_http(
    host: str,
    port: int,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> None:
    """Single ASGI Streamable HTTP entry point (Starlette + uvicorn)."""
    serve_uvicorn(
        host,
        port,
        dispatch_fn=dispatch_fn,
        health_fn=health_fn,
        log_fn=log_fn,
    )
