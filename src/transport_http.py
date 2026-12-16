"""无状态 Streamable HTTP 传输层（纯标准库，零业务模块依赖）。"""
from __future__ import annotations

import json
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable


def parse_http_addr(argv: list[str]) -> str | None:
    """只认 `--http host:port` / `--http=host:port`，其余参数忽略。"""
    for i, a in enumerate(argv):
        if a == "--http" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--http="):
            return a.split("=", 1)[1]
    return None


def serve_http(
    host: str,
    port: int,
    *,
    dispatch_fn: Callable[[dict[str, Any]], dict[str, Any] | None],
    health_fn: Callable[[], dict[str, Any]],
    log_fn: Callable[[str], None],
) -> None:
    """stateless HTTP：POST /mcp 收发 JSON-RPC，GET /healthz 探活。"""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            log_fn("http " + (fmt % args))

        def _json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _accepted(self) -> None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            # Streamable HTTP MCP 客户端关闭会话时可能发 DELETE /mcp
            self._json(200, {"ok": True})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/healthz":
                self._json(200, health_fn())
                return
            if self.path.rstrip("/") == "/mcp":
                self.send_response(405)
                self.send_header("Allow", "POST, DELETE, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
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
                if isinstance(req, list):
                    out = [r for r in (dispatch_fn(x) for x in req) if r is not None]
                    if out:
                        self._json(200, out)
                    else:
                        self._accepted()
                else:
                    resp = dispatch_fn(req)
                    if resp is None:
                        self._accepted()
                    else:
                        self._json(200, resp)
            except Exception as exc:  # noqa: BLE001
                log_fn(traceback.format_exc())
                self._json(500, {"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32603, "message": str(exc)}})

    srv = ThreadingHTTPServer((host, port), Handler)
    log_fn(f"http ready on http://{host}:{port}/mcp")
    srv.serve_forever()
