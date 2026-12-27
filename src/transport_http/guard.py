"""Loopback/CORS/Bearer guards, chunked body reader, server class, and session store."""
from __future__ import annotations

import hmac
import os
import re
import socket
import socketserver
import sys
import threading
import time
import uuid
from collections import OrderedDict
from http.server import ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urlparse

import envcfg

_LOOPBACK_NAMES = frozenset({
    "127.0.0.1",
    "localhost",
    "::1",
    "::ffff:127.0.0.1",
})

TOKEN_ENV = "DSH_RAG_TOKEN"
TOKEN_SUFFIX = "TOKEN"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
_PROTO_VER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_SESSIONS = 1024
MAX_BODY_BYTES = 4 * 1024 * 1024
CONN_TIMEOUT_SEC = 60.0


def sanitize_protocol_version(raw: Any) -> str:
    """Allow only safe ASCII protocol version tokens to prevent header injection/splitting."""
    if isinstance(raw, str):
        val = raw.strip()
        if _PROTO_VER_RE.fullmatch(val):
            return val
    return DEFAULT_PROTOCOL_VERSION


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
    """Accept only `--http host:port` / `--http=host:port`."""
    for i, a in enumerate(argv):
        if a == "--http" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--http="):
            return a.split("=", 1)[1]
    return None


def header_hostname(host_header: str) -> str:
    """Extract lowercase hostname from Host header (stripping port and brackets)."""
    value = (host_header or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return value
        return value[1:end].split("%", 1)[0]
    if value.count(":") > 1:
        return value.split("%", 1)[0]
    name, sep, port = value.partition(":")
    if sep and port.isdigit():
        return name
    return value


def bind_is_loopback(bind_host: str) -> bool:
    name = header_hostname(bind_host)
    return name in _LOOPBACK_NAMES or name.startswith("127.")


def _client_is_loopback(addr: str) -> bool:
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
    if origin is None:
        return None
    value = origin.strip()
    if not value or value.lower() == "null":
        return None
    try:
        parsed = urlparse(value)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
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
    """Return a block reason code when rejected, or None when allowed."""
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
    """Loopback-friendly HTTP server (IPv4/IPv6) avoiding blocking reverse-DNS in socket.getfqdn()."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Any, RequestHandlerClass: Any, bind_and_activate: bool = True) -> None:
        host = str(server_address[0]) if isinstance(server_address, tuple) and server_address else ""
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, RequestHandlerClass, bind_and_activate=bind_and_activate)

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
