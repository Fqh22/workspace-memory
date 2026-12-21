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
import socketserver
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

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


def serve_http(
    host: str,
    port: int,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
    server_class: type[ThreadingHTTPServer] = LocalThreadingHTTPServer,
) -> None:
    """Streamable HTTP transport: POST /mcp (JSON or single-event SSE), DELETE /mcp, GET /healthz."""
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

    def _drop_session(sid: str | None) -> None:
        if not sid:
            return
        with sessions_lock:
            sessions.pop(sid, None)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def address_string(self) -> str:
            return self._client_host()

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            log_fn("http " + (fmt % args))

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
            _drop_session((self.headers.get("Mcp-Session-Id") or "").strip())
            self._json(200, {"ok": True}, extra=self._protocol_headers())

        def do_GET(self) -> None:  # noqa: N802
            if self._forbidden():
                return
            if self.path.rstrip("/") == "/healthz":
                self._json(200, health_fn())
                return
            if self.path.rstrip("/") == "/mcp":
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
            if self.path.rstrip("/") not in ("/mcp", ""):
                self._json(404, {"ok": False, "error": "not found"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(n) if n else b""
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
