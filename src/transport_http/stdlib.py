"""Standard-library ThreadingHTTPServer fallback for Streamable HTTP transport."""
from __future__ import annotations

import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .asgi import serve_uvicorn
from .guard import (
    CONN_TIMEOUT_SEC,
    MAX_BODY_BYTES,
    _BodyTooLarge,
    _is_quiet_probe,
    _make_session_store,
    _read_chunked,
    _wants_sse_only,
    evaluate_request,
    sanitize_protocol_version,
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
        serve_uvicorn(
            host,
            port,
            dispatch_fn=dispatch_fn,
            health_fn=health_fn,
            log_fn=log_fn,
        )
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
            return {"MCP-Protocol-Version": sanitize_protocol_version(ver)}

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

        def do_HEAD(self) -> None:  # noqa: N802
            if self._forbidden():
                return
            self.send_response(405)
            self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_OPTIONS(self) -> None:  # noqa: N802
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
                self._json(404, {"ok": False, "error": "not found"}, close=True)
                return
            transfer_enc = (self.headers.get("Transfer-Encoding") or "").lower()
            try:
                if "chunked" in transfer_enc:
                    raw = _read_chunked(self.rfile, MAX_BODY_BYTES)
                else:
                    cl_header = self.headers.get("Content-Length")
                    n = 0 if (cl_header is None or not cl_header.strip()) else int(cl_header.strip())
                    if n < 0:
                        self._json(400, {"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32600, "message": "Invalid Content-Length"}}, close=True)
                        return
                    if n > MAX_BODY_BYTES:
                        self._json(413, {"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32600, "message": "Request body too large"}}, close=True)
                        return
                    raw = self.rfile.read(n) if n else b""
                    if len(raw) != n:
                        self._json(400, {"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32600, "message": "Truncated request body"}}, close=True)
                        return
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
            if isinstance(req, list) and (not req or not all(isinstance(x, dict) for x in req)):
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
                batch_has_non_init = isinstance(req, list) and any(x.get("method") != "initialize" for x in req)
                if req_sid and (not has_init or batch_has_non_init) and not _touch_session(req_sid):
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
                    if any(isinstance(r, dict) and "result" in r and isinstance(r["result"], dict) and "protocolVersion" in r["result"] for r in out):
                        extra["Mcp-Session-Id"] = _new_session()
                    elif req_sid:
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
