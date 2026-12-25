"""无状态 Streamable HTTP 传输层（纯标准库，零业务模块依赖）。

回环与跨站防护对齐 plugin/index.js 的 isLoopback：拒绝非回环 Host、
Sec-Fetch-Site: cross-site，以及与 Host 不一致的 http(s) Origin。
监听在回环地址时同时拒绝非回环对端。POST /mcp 只接受 application/json，
避免浏览器用 text/plain 这类简单请求直接写入。设置 DSH_RAG_TOKEN 后，
请求还须带 Authorization: Bearer（环境变量仍沿用 DSH_RAG_* 前缀）。
"""
from __future__ import annotations

import hmac
import json
import os
import socketserver
import sys
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urlparse

import envcfg

# 与 plugin/index.js isLoopbackName 保持同一组名字。Host 只认精确匹配，
# 不能用 startswith("127.")，否则 127.0.0.1.evil.com 会混进去。
_LOOPBACK_NAMES = frozenset({
    "127.0.0.1",
    "localhost",
    "::1",
    "::ffff:127.0.0.1",
})

# 项目原名 dsh-rag，环境变量保留 DSH_RAG_* 前缀（见 README）。
TOKEN_ENV = "DSH_RAG_TOKEN"
TOKEN_SUFFIX = "TOKEN"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
MAX_SESSIONS = 1024
MAX_BODY_BYTES = 4 * 1024 * 1024
CONN_TIMEOUT_SEC = 60.0


class _BodyTooLarge(ValueError):
    pass


def _read_chunked(rfile: Any, max_bytes: int) -> bytes:
    """Read HTTP/1.1 Transfer-Encoding: chunked body with an upper byte bound."""
    chunks: list[bytes] = []
    total = 0
    while True:
        size_line = rfile.readline(1024)
        if not size_line:
            raise ValueError("Unexpected EOF in chunked body")
        raw_size = size_line.split(b";", 1)[0].strip()
        try:
            chunk_len = int(raw_size, 16)
        except ValueError as exc:
            raise ValueError("Invalid chunk size") from exc
        if chunk_len < 0:
            raise ValueError("Negative chunk size")
        if chunk_len == 0:
            while True:
                trailer = rfile.readline(1024)
                if trailer in (b"\r\n", b"\n", b""):
                    break
            break
        total += chunk_len
        if total > max_bytes:
            raise _BodyTooLarge("Request body exceeds maximum size")
        data = rfile.read(chunk_len)
        if len(data) != chunk_len:
            raise ValueError("Truncated chunk data")
        crlf = rfile.readline(4)
        if crlf not in (b"\r\n", b"\n"):
            raise ValueError("Missing chunk terminator")
        chunks.append(data)
    return b"".join(chunks)


def _is_quiet_probe(msg: str) -> bool:
    if os.environ.get("WORKSPACE_MEMORY_HTTP_DEBUG") == "1":
        return False
    if ('"GET /.well-known/' in msg or '"GET /mcp/.well-known/' in msg) and " 404 " in msg:
        return True
    if ('"GET /mcp ' in msg or '"GET /mcp?' in msg) and " 405 " in msg:
        return True
    return False


def _wants_sse_only(accept_header: str | None) -> bool:
    """Return True only when Accept asks for text/event-stream without JSON or */*."""
    if not accept_header:
        return False
    types = [part.split(";", 1)[0].strip().lower() for part in accept_header.split(",") if part.strip()]
    return "text/event-stream" in types and "application/json" not in types and "*/*" not in types


def parse_http_addr(argv: list[str]) -> str | None:
    """只认 `--http host:port` / `--http=host:port`，其余参数忽略。"""
    for i, a in enumerate(argv):
        if a == "--http" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--http="):
            return a.split("=", 1)[1]
    return None


def header_hostname(host_header: str) -> str:
    """从 Host 头里取出主机名（去掉端口和方括号），已小写。"""
    value = (host_header or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return value
        return value[1:end].split("%", 1)[0]
    # 无方括号的 IPv6（::1）含多个冒号，不能按 host:port 切。
    if value.count(":") > 1:
        return value.split("%", 1)[0]
    name, sep, port = value.partition(":")
    if sep and port.isdigit():
        return name
    return value


def bind_is_loopback(bind_host: str) -> bool:
    """监听地址是否落在回环上。对端检查只在这种绑定时启用。"""
    name = header_hostname(bind_host)
    return name in _LOOPBACK_NAMES or name.startswith("127.")


def _client_is_loopback(addr: str) -> bool:
    """对端地址来自内核，不是请求头。空地址按插件逻辑放行。"""
    if not addr or not str(addr).strip():
        return True
    name = str(addr).strip().lower().split("%", 1)[0]
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    return name in _LOOPBACK_NAMES or name.startswith("127.")


def _is_mcp_post(method: str, path: str) -> bool:
    bare = (path or "").split("?", 1)[0].rstrip("/")
    return method.upper() == "POST" and bare in ("/mcp", "")


def _is_json_content_type(value: str | None) -> bool:
    if not value:
        return False
    media = value.split(";", 1)[0].strip().lower()
    return media == "application/json"


def configured_token() -> str:
    return envcfg.get(TOKEN_SUFFIX)


def _authorization_ok(authorization: str | None, expected: str) -> bool:
    if not authorization:
        return False
    scheme, sep, rest = authorization.strip().partition(" ")
    if not sep or scheme.lower() != "bearer":
        return False
    got = rest.strip().encode("utf-8")
    want = expected.encode("utf-8")
    return hmac.compare_digest(got, want)


def _origin_block_reason(origin: str | None, host_header: str) -> str | None:
    """http(s) Origin 必须是回环，且 authority 与 Host 头一致（含端口）。

    缺省和字面量 null 放行：非浏览器客户端不带 Origin。dsh-app:// 这类非 http
    源也放行，与面板一致，靠 Host 和对端地址挡住 DNS 重绑定。
    """
    if origin is None:
        return None
    value = origin.strip()
    if not value or value.lower() == "null":
        return None
    try:
        parsed = urlparse(value)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            # 没有 scheme 的值不是合法 Origin，不能当成桌面壳协议放行。
            return None if scheme else "origin"
        hostname = (parsed.hostname or "").lower()
        netloc = (parsed.netloc or "").lower()
    except ValueError:
        return "origin"
    if hostname not in _LOOPBACK_NAMES or netloc != host_header.strip().lower():
        return "origin"
    return None


def evaluate_request(
    *,
    method: str,
    path: str,
    host_header: str | None,
    origin: str | None,
    sec_fetch_site: str | None,
    content_type: str | None,
    authorization: str | None,
    client_host: str,
    bind_host: str,
) -> str | None:
    """拒绝时返回原因码，放行时返回 None。原因只用于日志，不写进响应。"""
    host_value = (host_header or "").strip()
    if header_hostname(host_value) not in _LOOPBACK_NAMES:
        return "host"
    if bind_is_loopback(bind_host) and not _client_is_loopback(client_host):
        return "client"
    if (sec_fetch_site or "").strip().lower() == "cross-site":
        return "fetch-site"
    origin_reason = _origin_block_reason(origin, host_value)
    if origin_reason:
        return origin_reason
    if _is_mcp_post(method, path) and not _is_json_content_type(content_type):
        return "content-type"
    expected = configured_token()
    if expected and not _authorization_ok(authorization, expected):
        return "auth"
    return None


class LocalThreadingHTTPServer(ThreadingHTTPServer):
    """Loopback-friendly HTTP server avoiding blocking reverse-DNS in socket.getfqdn()."""

    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def _make_session_store() -> tuple[
    Callable[[], str],
    Callable[[str], bool],
    Callable[[str | None], bool],
]:
    sessions: OrderedDict[str, float] = OrderedDict()
    sessions_lock = threading.Lock()

    def _new_session() -> str:
        sid = uuid.uuid4().hex
        with sessions_lock:
            sessions[sid] = time.time()
            sessions.move_to_end(sid)
            while len(sessions) > MAX_SESSIONS:
                sessions.popitem(last=False)
        return sid

    def _touch_session(sid: str) -> bool:
        with sessions_lock:
            if sid not in sessions:
                return False
            sessions[sid] = time.time()
            sessions.move_to_end(sid)
            return True

    def _drop_session(sid: str | None) -> bool:
        if not sid:
            return True
        with sessions_lock:
            return sessions.pop(sid, None) is not None

    return _new_session, _touch_session, _drop_session


def build_asgi_app(
    host: str,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
    port: int | None = None,
) -> Any:
    """Build a Starlette ASGI app exposing POST/DELETE/GET /mcp, GET /healthz, OPTIONS."""
    from contextlib import asynccontextmanager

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
        return {"MCP-Protocol-Version": ver or DEFAULT_PROTOCOL_VERSION}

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
            if req_sid and not _drop_session(req_sid):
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

        # POST
        if bare not in ("/mcp", ""):
            _log_access(method, path, 404)
            return _json_resp(404, {"ok": False, "error": "not found"})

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
        if isinstance(req, list) and not all(isinstance(x, dict) for x in req):
            _log_access(method, path, 400)
            return _json_resp(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})

        try:
            req_sid = (request.headers.get("mcp-session-id") or "").strip()
            has_init = (
                any(x.get("method") == "initialize" for x in req)
                if isinstance(req, list)
                else req.get("method") == "initialize"
            )
            if req_sid and not has_init and not _touch_session(req_sid):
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
                if req_sid:
                    extra["Mcp-Session-Id"] = req_sid
                if out:
                    _log_access(method, path, 200)
                    return _sse_resp(out, extra=extra) if use_sse else _json_resp(200, out, extra=extra)
                _log_access(method, path, 202)
                return Response(status_code=202, headers=extra)

            resp = await anyio.to_thread.run_sync(dispatch_fn, req)
            extra = _protocol_headers(request.headers, resp)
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

    methods = ["GET", "POST", "DELETE", "OPTIONS"]
    return Starlette(
        routes=[
            Route("/", handle_all, methods=methods),
            Route("/{path:path}", handle_all, methods=methods),
        ],
        lifespan=lifespan,
    )


def serve_http(
    host: str,
    port: int,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
    server_class: type[ThreadingHTTPServer] | None = None,
) -> None:
    """Streamable HTTP transport (uvicorn + Starlette by default; LocalThreadingHTTPServer when server_class is set)."""
    if server_class is None:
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
        return

    _new_session, _touch_session, _drop_session = _make_session_store()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            self._in_request = False
            super().setup()
            try:
                self.connection.settimeout(CONN_TIMEOUT_SEC)
            except OSError:
                pass

        def parse_request(self) -> bool:
            self._in_request = True
            return super().parse_request()

        def handle_one_request(self) -> None:
            self._in_request = False
            try:
                super().handle_one_request()
            finally:
                self._in_request = False

        def log_error(self, fmt: str, *args: Any) -> None:
            if (
                not getattr(self, "_in_request", False)
                and fmt.startswith("Request timed out:")
                and os.environ.get("WORKSPACE_MEMORY_HTTP_DEBUG") != "1"
            ):
                return
            super().log_error(fmt, *args)

        def address_string(self) -> str:
            return self._client_host()

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            line = fmt % args
            if _is_quiet_probe(line):
                return
            log_fn("http " + line)

        def _protocol_headers(self, resp: Any = None) -> dict[str, str]:
            ver = (self.headers.get("MCP-Protocol-Version") or "").strip()
            if not ver and isinstance(resp, dict):
                res = resp.get("result")
                if isinstance(res, dict) and isinstance(res.get("protocolVersion"), str):
                    ver = res["protocolVersion"].strip()
            return {"MCP-Protocol-Version": ver or DEFAULT_PROTOCOL_VERSION}

        def _json(
            self,
            code: int,
            obj: Any,
            *,
            close: bool = False,
            extra: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _sse(self, obj: Any, *, extra: dict[str, str] | None = None) -> None:
            data = json.dumps(obj, ensure_ascii=False)
            body = f"event: message\ndata: {data}\n\n".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _accepted(self, extra: dict[str, str] | None = None) -> None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            self.end_headers()

        def _client_host(self) -> str:
            addr = self.client_address
            if isinstance(addr, tuple) and addr:
                return str(addr[0])
            if isinstance(addr, str):
                return addr
            return ""

        def _forbidden(self) -> bool:
            reason = evaluate_request(
                method=self.command,
                path=self.path,
                host_header=self.headers.get("Host"),
                origin=self.headers.get("Origin"),
                sec_fetch_site=self.headers.get("Sec-Fetch-Site"),
                content_type=self.headers.get("Content-Type"),
                authorization=self.headers.get("Authorization"),
                client_host=self._client_host(),
                bind_host=host,
            )
            if reason is None:
                return False
            target = self.path.split("?", 1)[0]
            log_fn(f"http forbidden {self.command} {target} ({reason})")
            if reason == "auth":
                self._json(
                    401,
                    {"ok": False, "error": "unauthorized"},
                    close=True,
                    extra={"WWW-Authenticate": "Bearer"},
                )
            else:
                self._json(403, {"ok": False, "error": "forbidden"}, close=True)
            return True

        def do_OPTIONS(self) -> None:  # noqa: N802
            # 不回 Access-Control-Allow-Origin：跨站预检不能因此放行。
            if self._forbidden():
                return
            self.send_response(204)
            self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            if self._forbidden():
                return
            bare = self.path.split("?", 1)[0].rstrip("/")
            if bare not in ("/mcp", ""):
                self._json(404, {"ok": False, "error": "not found"})
                return
            req_sid = (self.headers.get("Mcp-Session-Id") or "").strip()
            if req_sid and not _drop_session(req_sid):
                self._json(404, {"ok": False, "error": "session not found"}, extra=self._protocol_headers())
                return
            self._json(200, {"ok": True}, extra=self._protocol_headers())

        def do_GET(self) -> None:  # noqa: N802
            if self._forbidden():
                return
            bare = self.path.split("?", 1)[0].rstrip("/")
            if bare == "/healthz":
                self._json(200, health_fn())
                return
            if bare == "/mcp":
                self.send_response(405)
                self.send_header("Allow", "POST, DELETE, OPTIONS")
                self.send_header("MCP-Protocol-Version", self._protocol_headers()["MCP-Protocol-Version"])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self._forbidden():
                return
            bare = self.path.split("?", 1)[0].rstrip("/")
            if bare not in ("/mcp", ""):
                self._json(404, {"ok": False, "error": "not found"})
                return
            transfer_enc = (self.headers.get("Transfer-Encoding") or "").lower()
            try:
                if "chunked" in transfer_enc:
                    raw = _read_chunked(self.rfile, MAX_BODY_BYTES)
                else:
                    cl_header = self.headers.get("Content-Length")
                    if cl_header is None or not cl_header.strip():
                        n = 0
                    else:
                        n = int(cl_header.strip())
                    if n < 0:
                        self._json(400, {"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32600, "message": "Invalid Content-Length"}}, close=True)
                        return
                    if n > MAX_BODY_BYTES:
                        self._json(413, {"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32600, "message": "Request body too large"}}, close=True)
                        return
                    raw = self.rfile.read(n) if n else b""
            except _BodyTooLarge:
                self._json(413, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Request body too large"}}, close=True)
                return
            except ValueError:
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Content-Length or chunked body"}}, close=True)
                return
            try:
                req = json.loads(raw or b"null")
            except json.JSONDecodeError:
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32700, "message": "Parse error"}})
                return
            if not isinstance(req, (dict, list)):
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
                return
            if isinstance(req, list) and not all(isinstance(x, dict) for x in req):
                self._json(400, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "Invalid Request"}})
                return
            try:
                req_sid = (self.headers.get("Mcp-Session-Id") or "").strip()
                has_init = (
                    any(x.get("method") == "initialize" for x in req)
                    if isinstance(req, list)
                    else req.get("method") == "initialize"
                )
                if req_sid and not has_init and not _touch_session(req_sid):
                    log_fn("http session not found (client should re-initialize)")
                    err_id = req.get("id") if isinstance(req, dict) else None
                    self._json(
                        404,
                        {"jsonrpc": "2.0", "id": err_id,
                         "error": {"code": -32001, "message": "Session not found"}},
                        extra=self._protocol_headers(),
                    )
                    return
                use_sse = _wants_sse_only(self.headers.get("Accept"))
                if isinstance(req, list):
                    out = [r for r in (dispatch_fn(x) for x in req) if r is not None]
                    extra = self._protocol_headers(out[0] if out else None)
                    if req_sid:
                        extra["Mcp-Session-Id"] = req_sid
                    if out:
                        if use_sse:
                            self._sse(out, extra=extra)
                        else:
                            self._json(200, out, extra=extra)
                    else:
                        self._accepted(extra=extra)
                else:
                    resp = dispatch_fn(req)
                    extra = self._protocol_headers(resp)
                    if req.get("method") == "initialize" and isinstance(resp, dict) and "result" in resp:
                        extra["Mcp-Session-Id"] = _new_session()
                    elif req_sid:
                        extra["Mcp-Session-Id"] = req_sid
                    if resp is None:
                        self._accepted(extra=extra)
                    elif use_sse:
                        self._sse(resp, extra=extra)
                    else:
                        self._json(200, resp, extra=extra)
            except Exception as exc:  # noqa: BLE001
                log_fn(traceback.format_exc())
                self._json(500, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32603, "message": str(exc)}})

    srv = server_class((host, port), Handler)
    log_fn(f"http ready on http://{host}:{port}/mcp")
    srv.serve_forever()
