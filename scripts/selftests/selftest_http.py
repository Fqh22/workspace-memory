"""HTTP 传输自测（P4）：stateless JSON-RPC over POST。

验证 stdio 之外的第二个传输层能用，且和 stdio 共用同一份 `dispatch`：
如果两条通道各写一份分派逻辑，迟早出现「stdio 能跑、HTTP 少个分支」。

跑法：.venv\\Scripts\\python.exe scripts\\selftest_http.py
"""
from __future__ import annotations

import http.client
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest.mock
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))
import transport_http  # noqa: E402

PY = Path(os.environ["DSH_RAG_PYTHON"]) if os.environ.get("DSH_RAG_PYTHON") else (ROOT / ".venv" / "Scripts" / "python.exe")
if not PY.exists():
    PY = Path(sys.executable)

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  ✓", name)
    else:
        FAIL += 1
        print("  ✗", name, "|", detail)


def free_port() -> int:
    for _ in range(20):
        port = random.randint(55100, 55900)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到空闲端口")


def post(port: int, payload, timeout=15):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp", data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode("utf-8", "replace")


def exchange(port: int, method: str, target: str, body: bytes | None = None,
             headers: dict[str, str] | None = None, timeout: float = 5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, target, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        header_map = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, raw, header_map
    finally:
        conn.close()


def _loads(raw: bytes):
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


def _guard(**kwargs):
    base = dict(
        method="POST",
        path="/mcp",
        host_header="127.0.0.1:8765",
        origin=None,
        sec_fetch_site=None,
        content_type="application/json",
        authorization=None,
        client_host="127.0.0.1",
        bind_host="127.0.0.1",
    )
    base.update(kwargs)
    return transport_http.evaluate_request(**base)


def test_guard_matrix() -> None:
    """纯函数：套接字伪造不了的对端地址、Origin 解析和令牌判断。"""
    print("== 传输层防护（决策） ==")
    saved = os.environ.get("DSH_RAG_TOKEN")
    saved_current = os.environ.get("WORKSPACE_MEMORY_TOKEN")
    os.environ.pop("DSH_RAG_TOKEN", None)
    os.environ.pop("WORKSPACE_MEMORY_TOKEN", None)
    try:
        check("回环 JSON POST 放行", _guard() is None)
        got = _guard(host_header="evil.example.com")
        check("非回环 Host 拒绝", got == "host", str(got))
        got = _guard(host_header="evil.example.com:8765")
        check("带端口的非回环 Host 拒绝", got == "host", str(got))
        got = _guard(host_header="127.0.0.1.evil.com")
        check("回环后缀的 DNS 名拒绝", got == "host", str(got))
        got = _guard(host_header="")
        check("缺少 Host 拒绝", got == "host", str(got))
        check("localhost Host 放行", _guard(host_header="localhost:8765") is None)
        check("IPv6 回环 Host 放行", _guard(host_header="[::1]:8765") is None)
        check("大小写 localhost 放行", _guard(host_header="LocalHost:8765") is None)

        got = _guard(client_host="10.1.2.3")
        check("回环监听时拒绝非回环对端", got == "client", str(got))
        got = _guard(client_host="8.8.8.8", bind_host="0.0.0.0")
        check("非回环监听不按对端拦截", got is None, str(got))
        got = _guard(client_host="8.8.8.8", bind_host="0.0.0.0", host_header="192.168.1.5:8765")
        check("非回环监听仍拒绝非回环 Host", got == "host", str(got))
        check("127 网段对端放行", _guard(client_host="127.8.8.8") is None)
        check("空对端放行", _guard(client_host="") is None)
        check("::1 对端放行", _guard(client_host="::1", bind_host="::1") is None)
        check("IPv4 映射回环对端放行", _guard(client_host="::ffff:127.0.0.1") is None)

        got = _guard(sec_fetch_site="cross-site")
        check("Sec-Fetch-Site cross-site 拒绝", got == "fetch-site", str(got))
        check("Sec-Fetch-Site same-origin 放行", _guard(sec_fetch_site="same-origin") is None)
        check("Sec-Fetch-Site 缺省放行", _guard(sec_fetch_site=None) is None)

        got = _guard(origin="https://evil.example.com")
        check("外部 Origin 拒绝", got == "origin", str(got))
        got = _guard(origin="http://127.0.0.1:9")
        check("回环但端口不一致的 Origin 拒绝", got == "origin", str(got))
        got = _guard(origin="http://localhost:8765")
        check("localhost Origin 对不上 127.0.0.1 Host", got == "origin", str(got))
        got = _guard(origin="http://evil.com@127.0.0.1:8765")
        check("带 userinfo 的 Origin 拒绝", got == "origin", str(got))
        got = _guard(origin="http://127.0.0.1:8765.evil.com")
        check("端口后拼接域名的 Origin 拒绝", got == "origin", str(got))
        check("同 Host 的 Origin 放行", _guard(origin="http://127.0.0.1:8765") is None)
        check("Origin null 放行", _guard(origin="null") is None)
        check("缺省 Origin 放行", _guard(origin=None) is None)
        check("非 http Origin 放行", _guard(origin="dsh-app://panel") is None)
        check("Origin 主机名大小写不敏感", _guard(
            host_header="localhost:8765", origin="http://LOCALHOST:8765") is None)

        got = _guard(content_type="text/plain")
        check("text/plain 拒绝", got == "content-type", str(got))
        got = _guard(content_type="application/x-www-form-urlencoded")
        check("表单 Content-Type 拒绝", got == "content-type", str(got))
        got = _guard(content_type=None)
        check("缺少 Content-Type 拒绝", got == "content-type", str(got))
        got = _guard(content_type="text/plain; charset=application/json")
        check("text/plain 伪装 charset 拒绝", got == "content-type", str(got))
        check("application/json 放行", _guard(content_type="application/json") is None)
        check("带 charset 的 JSON 放行", _guard(content_type="application/json; charset=utf-8") is None)
        check("Content-Type 大小写不敏感", _guard(content_type="Application/JSON") is None)
        check("GET /healthz 不要求 JSON", _guard(
            method="GET", path="/healthz", content_type=None) is None)
        check("DELETE /mcp 不要求 JSON", _guard(
            method="DELETE", path="/mcp", content_type=None) is None)

        os.environ["DSH_RAG_TOKEN"] = "   "
        check("空白令牌视为未设置", _guard(authorization=None) is None)
        os.environ["DSH_RAG_TOKEN"] = "s3cret"
        got = _guard(authorization=None)
        check("设置令牌后缺省 Authorization 拒绝", got == "auth", str(got))
        got = _guard(authorization="Bearer wrong")
        check("错误令牌拒绝", got == "auth", str(got))
        got = _guard(authorization="Basic s3cret")
        check("非 Bearer 方案拒绝", got == "auth", str(got))
        check("正确 Bearer 放行", _guard(authorization="Bearer s3cret") is None)
        check("Bearer 方案大小写不敏感", _guard(authorization="bearer s3cret") is None)
        got = _guard(method="GET", path="/healthz", content_type=None, authorization=None)
        check("设置令牌后 healthz 也要鉴权", got == "auth", str(got))
        # 策略检查优先于令牌，避免用 401 把 Host 是否合法告诉外面。
        got = _guard(host_header="evil.example.com", authorization="Bearer s3cret")
        check("令牌不能放过非回环 Host", got == "host", str(got))
    finally:
        if saved is None:
            os.environ.pop("DSH_RAG_TOKEN", None)
        else:
            os.environ["DSH_RAG_TOKEN"] = saved
        if saved_current is None:
            os.environ.pop("WORKSPACE_MEMORY_TOKEN", None)
        else:
            os.environ["WORKSPACE_MEMORY_TOKEN"] = saved_current


class _PeerServer(transport_http.LocalThreadingHTTPServer):
    allow_reuse_address = True
    peer = ("127.0.0.1", 1)

    def get_request(self):
        conn, _addr = super().get_request()
        return conn, self.peer


def _serve_until(host: str, port: int, dispatch, server_class, holder: dict) -> None:
    class _Mark(server_class):
        def server_activate(self):
            super().server_activate()
            holder["srv"] = self

    transport_http.serve_http(
        host,
        port,
        dispatch_fn=dispatch,
        health_fn=lambda: {"ok": True, "server": "test"},
        log_fn=lambda _msg: None,
        server_class=_Mark,
    )


def _wait_server(holder: dict, port: int) -> bool:
    deadline = time.time() + 5
    while time.time() < deadline:
        if "srv" in holder:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return True
            except OSError:
                pass
        time.sleep(0.05)
    return False


def _stop_server(holder: dict, thread: threading.Thread) -> None:
    srv = holder.get("srv")
    if srv is not None:
        srv.shutdown()
        srv.server_close()
    thread.join(timeout=3)


def test_handler_dispatch_guard() -> None:
    """进程内服务器：伪造请求不能进 dispatch，非回环对端在回环监听上被拒绝。"""
    print("\n== 传输层防护（处理器） ==")
    saved = os.environ.get("DSH_RAG_TOKEN")
    saved_current = os.environ.get("WORKSPACE_MEMORY_TOKEN")
    os.environ.pop("DSH_RAG_TOKEN", None)
    os.environ.pop("WORKSPACE_MEMORY_TOKEN", None)
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
    try:
        with unittest.mock.patch(
            "socket.getfqdn", side_effect=AssertionError("must not call getfqdn")
        ):
            probe_srv = transport_http.LocalThreadingHTTPServer(
                ("127.0.0.1", 0), BaseHTTPRequestHandler
            )
            probe_srv.server_close()
        check("LocalThreadingHTTPServer 绑定不调用 socket.getfqdn", True)

        calls: list = []

        def dispatch(req):
            calls.append(req)
            return {"jsonrpc": "2.0", "id": req.get("id"), "result": {"ok": True}}

        port = free_port()
        holder: dict = {}
        _PeerServer.peer = ("127.0.0.1", 1)
        thread = threading.Thread(
            target=_serve_until,
            args=("127.0.0.1", port, dispatch, _PeerServer, holder),
            daemon=True,
        )
        thread.start()
        ready = _wait_server(holder, port)
        check("处理器测试服务就绪", ready)
        if not ready:
            _stop_server(holder, thread)
            return
        try:
            host = f"127.0.0.1:{port}"
            json_headers = {"Host": host, "Content-Type": "application/json"}
            code, _raw, _ = exchange(port, "POST", "/mcp", ping, json_headers)
            check("回环对端的 JSON POST 进入 dispatch", code == 200 and len(calls) == 1, str(code))

            before = len(calls)
            code, raw, hdrs = exchange(
                port, "POST", "/mcp", b"{not json",
                {"Host": "evil.example.com", "Content-Type": "application/json"},
            )
            check("伪造 Host 在解析前 403", code == 403 and _loads(raw).get("error") == "forbidden",
                  f"{code} {raw!r}")
            check("伪造 Host 没有调用 dispatch", len(calls) == before)
            check("403 不带 CORS 放行头", "access-control-allow-origin" not in hdrs)

            before = len(calls)
            code, raw, _ = exchange(
                port, "POST", "/mcp", ping,
                {"Host": host, "Content-Type": "text/plain", "Origin": "https://evil.example.com"},
            )
            check("text/plain + 外部 Origin 403 且不 dispatch",
                  code == 403 and len(calls) == before, f"{code} {raw!r}")

            before = len(calls)
            code, _raw, _ = exchange(
                port, "POST", "/mcp", ping,
                {"Host": host, "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            )
            check("Sec-Fetch-Site cross-site 403 且不 dispatch",
                  code == 403 and len(calls) == before, str(code))

            code, raw, hdrs = exchange(port, "OPTIONS", "/mcp", None, {"Host": host})
            check("回环 OPTIONS 204", code == 204, str(code))
            check("OPTIONS 不回 Access-Control-Allow-Origin",
                  "access-control-allow-origin" not in hdrs, str(hdrs))
            code, raw, _ = exchange(port, "OPTIONS", "/mcp", None, {"Host": "evil.example.com"})
            check("伪造 Host 的 OPTIONS 403", code == 403, f"{code} {raw!r}")

            code, raw, _ = exchange(port, "DELETE", "/mcp", None, {"Host": "evil.example.com"})
            check("伪造 Host 的 DELETE 403", code == 403, f"{code} {raw!r}")
            code, raw, _ = exchange(port, "DELETE", "/mcp", None, {"Host": host})
            check("回环 DELETE /mcp 200", code == 200 and _loads(raw).get("ok") is True, f"{code} {raw!r}")

            code, raw, _ = exchange(port, "GET", "/healthz", None, {"Host": "evil.example.com"})
            check("伪造 Host 的 healthz 403", code == 403 and _loads(raw).get("server") != "test",
                  f"{code} {raw!r}")
            code, raw, _ = exchange(
                port, "GET", "/healthz", None,
                {"Host": host, "Origin": "https://evil.example.com"},
            )
            check("跨源 healthz 403", code == 403, f"{code} {raw!r}")
        finally:
            _stop_server(holder, thread)

        calls.clear()
        port = free_port()
        holder = {}
        _PeerServer.peer = ("10.9.8.7", 1)
        thread = threading.Thread(
            target=_serve_until,
            args=("127.0.0.1", port, dispatch, _PeerServer, holder),
            daemon=True,
        )
        thread.start()
        ready = _wait_server(holder, port)
        check("伪造对端的服务就绪", ready)
        if not ready:
            _stop_server(holder, thread)
            return
        try:
            code, raw, _ = exchange(
                port, "POST", "/mcp", ping,
                {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
            )
            check("回环监听拒绝非回环对端", code == 403 and calls == [], f"{code} {raw!r}")
        finally:
            _stop_server(holder, thread)

        calls.clear()
        port = free_port()
        holder = {}
        _PeerServer.peer = ("10.9.8.7", 1)
        thread = threading.Thread(
            target=_serve_until,
            args=("0.0.0.0", port, dispatch, _PeerServer, holder),
            daemon=True,
        )
        thread.start()
        ready = _wait_server(holder, port)
        check("非回环监听测试服务就绪", ready)
        if not ready:
            _stop_server(holder, thread)
            return
        try:
            code, raw, _ = exchange(
                port, "POST", "/mcp", ping,
                {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
            )
            body = _loads(raw)
            check("非回环监听不因对端地址拒绝",
                  code == 200 and body.get("result", {}).get("ok") is True and len(calls) == 1,
                  f"{code} {raw!r}")
        finally:
            _stop_server(holder, thread)
    finally:
        if saved is None:
            os.environ.pop("DSH_RAG_TOKEN", None)
        else:
            os.environ["DSH_RAG_TOKEN"] = saved
        if saved_current is None:
            os.environ.pop("WORKSPACE_MEMORY_TOKEN", None)
        else:
            os.environ["WORKSPACE_MEMORY_TOKEN"] = saved_current


def test_live_cross_site(port: int) -> None:
    """真实 MCP 进程：复现伪造 Host / Origin / Content-Type，并确认没有写入记忆。"""
    print("\n== 跨站与 DNS 重绑定 ==")
    forged = "ForgedMarkerXq7"
    legit = "LegitMarkerXq7"
    remember = {
        "jsonrpc": "2.0",
        "id": 41,
        "method": "tools/call",
        "params": {"name": "remember", "arguments": {
            "project": "shared",
            "kind": "fact",
            "title": forged,
            "content": forged,
        }},
    }
    body = json.dumps(remember).encode("utf-8")
    host = f"127.0.0.1:{port}"

    def forbidden(name: str, headers: dict[str, str], payload: bytes = body) -> None:
        code, raw, hdrs = exchange(port, "POST", "/mcp", payload, headers)
        parsed = _loads(raw)
        check(name, code == 403 and isinstance(parsed, dict) and parsed.get("error") == "forbidden",
              f"{code} {raw!r}")
        check(name + " 无 CORS", "access-control-allow-origin" not in hdrs)

    forbidden("Host evil.example.com → 403", {
        "Host": "evil.example.com",
        "Content-Type": "application/json",
    })
    forbidden("外部 Origin → 403", {
        "Host": host,
        "Content-Type": "application/json",
        "Origin": "https://evil.example.com",
    })
    forbidden("Content-Type text/plain → 403", {
        "Host": host,
        "Content-Type": "text/plain",
    })
    forbidden("Sec-Fetch-Site cross-site → 403", {
        "Host": host,
        "Content-Type": "application/json",
        "Sec-Fetch-Site": "cross-site",
    })
    code, raw, _ = exchange(
        port, "POST", "/mcp", b"{not json",
        {"Host": "evil.example.com", "Content-Type": "application/json"},
    )
    check("伪造 Host 的非法 JSON 是 403 而不是 400",
          code == 403 and _loads(raw).get("error") == "forbidden", f"{code} {raw!r}")

    code, raw, _ = exchange(
        port, "POST", "/mcp",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"),
        {"Host": "evil.example.com:9", "Content-Type": "application/json"},
    )
    check("伪造 Host 的通知不是 202", code == 403, str(code))

    ok_headers = {
        "Host": host,
        "Content-Type": "application/json; charset=utf-8",
        "Origin": f"http://127.0.0.1:{port}",
        "Sec-Fetch-Site": "same-origin",
    }
    code, raw, _ = exchange(
        port, "POST", "/mcp",
        json.dumps({"jsonrpc": "2.0", "id": 42, "method": "ping"}).encode("utf-8"),
        ok_headers,
    )
    parsed = _loads(raw)
    check("同端口 Origin + charset JSON 仍是 200",
          code == 200 and parsed.get("result") == {}, f"{code} {raw!r}")

    code, raw, _ = exchange(port, "DELETE", "/mcp", None, {"Host": "evil.example.com"})
    check("真实服务伪造 Host 的 DELETE 403", code == 403, f"{code} {raw!r}")
    code, raw, _ = exchange(port, "DELETE", "/mcp", None, {"Host": host})
    check("真实服务回环 DELETE /mcp 200", code == 200 and _loads(raw).get("ok") is True, f"{code} {raw!r}")
    code, raw, _ = exchange(port, "DELETE", "/nope", None, {"Host": host})
    check("DELETE 未知路径 404", code == 404, str(code))

    code, raw, hdrs = exchange(port, "OPTIONS", "/mcp", None, {"Host": host})
    check("真实服务回环 OPTIONS 204", code == 204 and not raw, str(code))
    check("真实服务 OPTIONS 无 CORS 头", "access-control-allow-origin" not in hdrs)
    code, _raw, _ = exchange(
        port, "OPTIONS", "/mcp", None,
        {"Host": host, "Origin": "https://evil.example.com", "Sec-Fetch-Site": "cross-site"},
    )
    check("跨站 OPTIONS 403", code == 403, str(code))

    code, raw, _ = exchange(port, "GET", "/healthz", None, {"Host": "evil.example.com"})
    check("真实服务伪造 Host 的 healthz 403", code == 403, f"{code} {raw!r}")
    code, raw, _ = exchange(
        port, "GET", "/healthz", None,
        {"Host": host, "Sec-Fetch-Site": "cross-site"},
    )
    check("cross-site healthz 403", code == 403, f"{code} {raw!r}")
    code, raw, _ = exchange(port, "GET", "/mcp", None, {"Host": "evil.example.com"})
    check("伪造 Host 的 GET /mcp 403", code == 403, f"{code} {raw!r}")

    code, wrote = post(port, {"jsonrpc": "2.0", "id": 43, "method": "tools/call", "params": {
        "name": "remember",
        "arguments": {"project": "shared", "kind": "fact", "title": legit, "content": legit},
    }})
    wrote_text = json.dumps(wrote, ensure_ascii=False)
    check("合法回环 remember 成功", code == 200 and "已写入记忆" in wrote_text, wrote_text[:160])

    def recalled(query: str) -> str:
        status, response = post(port, {"jsonrpc": "2.0", "id": 44, "method": "tools/call", "params": {
            "name": "recall",
            "arguments": {"query": query, "project": "shared"},
        }})
        check(f"recall {query} 可调用", status == 200, str(status))
        return json.dumps(response, ensure_ascii=False)

    legit_hit = recalled(legit)
    forged_hit = recalled(forged)
    code, ambiguous = post(port, {"jsonrpc": "2.0", "id": 45, "method": "tools/call", "params": {
        "name": "recall", "arguments": {"query": legit},
    }})
    check("HTTP recall 省略项目时要求明确范围",
          code == 200 and ambiguous["result"].get("isError") and legit not in str(ambiguous))
    check("合法写入能被检索到", "未检索到" not in legit_hit and "检索到" in legit_hit, legit_hit[:220])
    check("伪造请求没有写入记忆", "未检索到" in forged_hit, forged_hit[:220])


def test_bearer(base_env: dict, tmp: Path) -> None:
    print("\n== 可选 Bearer ==")
    port = free_port()
    env = dict(base_env)
    env.pop("WORKSPACE_MEMORY_TOKEN", None)
    env["DSH_RAG_TOKEN"] = "local-test-token"
    env["DSH_RAG_DB"] = str(tmp / "http-auth.db")
    proc = subprocess.Popen(
        [str(PY), str(SRC / "server.py"), "--http", f"127.0.0.1:{port}"],
        cwd=str(SRC), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    ping = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
    host = f"127.0.0.1:{port}"
    try:
        ready = False
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                code, raw, _ = exchange(
                    port, "GET", "/healthz", None,
                    {"Host": host, "Authorization": "Bearer local-test-token"},
                )
                if code == 200 and _loads(raw).get("ok") is True:
                    ready = True
                    break
            except (ConnectionError, TimeoutError, OSError):
                if proc.poll() is not None:
                    break
            time.sleep(0.3)
        check("带令牌的服务在 20s 内就绪", ready)
        if not ready:
            return

        code, raw, hdrs = exchange(port, "GET", "/healthz", None, {"Host": host})
        check("未带令牌的 healthz 401", code == 401 and _loads(raw).get("error") == "unauthorized",
              f"{code} {raw!r}")
        check("401 带 WWW-Authenticate", hdrs.get("www-authenticate", "").lower().startswith("bearer"),
              str(hdrs.get("www-authenticate")))

        code, raw, _ = exchange(
            port, "POST", "/mcp", ping,
            {"Host": host, "Content-Type": "application/json", "Authorization": "Bearer wrong"},
        )
        check("错误令牌的 POST 401", code == 401, f"{code} {raw!r}")
        code, raw, _ = exchange(
            port, "POST", "/mcp", ping,
            {"Host": "evil.example.com", "Content-Type": "application/json",
             "Authorization": "Bearer local-test-token"},
        )
        check("正确令牌仍拒绝伪造 Host", code == 403, f"{code} {raw!r}")
        code, raw, _ = exchange(
            port, "POST", "/mcp", ping,
            {"Host": host, "Content-Type": "text/plain",
             "Authorization": "Bearer local-test-token"},
        )
        check("正确令牌仍拒绝 text/plain", code == 403, f"{code} {raw!r}")
        code, raw, _ = exchange(
            port, "POST", "/mcp", ping,
            {"Host": host, "Content-Type": "application/json",
             "Authorization": "Bearer local-test-token"},
        )
        parsed = _loads(raw)
        check("正确令牌的回环 JSON POST 200",
              code == 200 and parsed.get("result") == {}, f"{code} {raw!r}")
        code, raw, _ = exchange(
            port, "GET", "/healthz", None,
            {"Host": host, "Authorization": "Bearer local-test-token"},
        )
        check("正确令牌的 healthz 200", code == 200 and _loads(raw).get("server") == "workspace-memory",
              f"{code} {raw!r}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    test_guard_matrix()
    test_handler_dispatch_guard()

    tmp = Path(tempfile.mkdtemp(prefix="dshrag-http-"))
    project = tmp / "projects" / "shared"
    project.mkdir(parents=True)
    manual = project.parent / "manual"
    manual.mkdir()
    (manual / "HANDOFF.md").write_bytes("# 手工看板\n".encode("utf-8"))
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKSPACE_MEMORY_")}
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(SRC),
        "DSH_RAG_DB": str(tmp / "http.db"),
        "DSH_RAG_DATA": str(tmp),
        "DSH_RAG_PROJECTS_ROOT": str(tmp / "projects"),
        "DSH_RAG_HANDOFFS_ROOT": str(tmp / "handoffs"),
        "DSH_RAG_EMBED": "off",
        "DSH_RAG_STARTUP_ARCHIVE": "0",
        "WORKSPACE_MEMORY_LANG": "zh",
    })
    env.pop("DSH_RAG_TOKEN", None)
    env.pop("WORKSPACE_MEMORY_TOKEN", None)
    proc = subprocess.Popen(
        [str(PY), str(SRC / "server.py"), "--http", f"127.0.0.1:{port}"],
        cwd=str(SRC), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        print("== 启动 ==")
        ready = False
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
                    health = json.loads(r.read())
                ready = True
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if proc.poll() is not None:
                    break
                time.sleep(0.3)
        check("服务在 20s 内就绪", ready)
        if not ready:
            return 1
        check("healthz 带 server/version", health.get("server") == "workspace-memory" and bool(health.get("version")),
              str(health))

        print("\n== 协议 ==")
        code, init = post(port, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}}})
        check("initialize 200", code == 200, str(code))
        check("协议版本回声", init["result"]["protocolVersion"] == "2025-06-18", str(init.get("result")))
        check("serverInfo 正确", init["result"]["serverInfo"]["name"] == "workspace-memory")

        code, lst = post(port, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in lst["result"]["tools"]}
        check("tools/list 返回工具面", {"recall", "remember", "handoff_pack", "doctor"} <= names,
              str(sorted(names)[:6]))

        code, call = post(port, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "memory_stats", "arguments": {}}})
        text = "".join(c.get("text", "") for c in call["result"]["content"])
        check("tools/call 能执行", "记忆总数" in text, text[:80])

        code, note = post(port, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        check("通知返回 202（无响应体）", code == 202 and note is None, str((code, note)))

        sse_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp", headers={"Accept": "text/event-stream"},
        )
        try:
            with urllib.request.urlopen(sse_req, timeout=5) as r:
                sse_status = r.status
        except urllib.error.HTTPError as e:
            sse_status = e.code
        check("无 SSE 的 GET /mcp 返回 405", sse_status == 405, str(sse_status))

        def call_tool(name, **arguments):
            status, response = post(port, {
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            })
            assert status == 200, response
            return response["result"]

        write = call_tool("checkpoint_put", project="shared", goal="MCP 初始目标")
        state = call_tool("handoff_get", project="shared")["structuredContent"]
        target = project / "HANDOFF.md"
        check("已发布看板与 MCP 一致", write["structuredContent"]["publication"]["status"] == "synced"
              and state["markdown"] == target.read_text(encoding="utf-8"))

        note = tmp / "reviewed.md"
        note.write_text("CLI 确认的新摘要", encoding="utf-8")
        subprocess.run([
            str(PY), "-B", str(SRC / "cli.py"), "handoff_publish", "--project", "shared",
            "--file", str(note), "--expected-revision", state["revision"],
        ], env=env, check=True, capture_output=True, timeout=10)
        latest = call_tool("handoff_get", project="shared")["structuredContent"]
        check("CLI 新摘要对 MCP 可见", "CLI 确认的新摘要" in latest["markdown"]
              and latest["markdown"] == target.read_text(encoding="utf-8"))

        stale = call_tool("checkpoint_put", project="shared", goal="过时的写入", expected_revision=state["revision"])
        check("拒绝旧版本，保留已发布文件", stale.get("isError", False)
              and stale["structuredContent"]["publication"]["status"] == "conflict"
              and target.read_text(encoding="utf-8") == latest["markdown"])
        call_tool("checkpoint_put", project="shared", next=["接续 CLI 摘要"], expected_revision=latest["revision"])
        check("采用 CLI 摘要后不继承旧结构化字段", "接续 CLI 摘要" in target.read_text(encoding="utf-8")
              and "MCP 初始目标" not in target.read_text(encoding="utf-8"))

        concurrent_revision = call_tool("handoff_get", project="shared")["structuredContent"]["revision"]
        with ThreadPoolExecutor(max_workers=2) as workers:
            updates = [workers.submit(call_tool, "checkpoint_put", project="shared", goal=goal,
                                      expected_revision=concurrent_revision) for goal in ("甲", "乙")]
            statuses = sorted(result.result()["structuredContent"]["publication"]["status"] for result in updates)
        check("两个客户端提交同一个版本，仅一个成功", statuses == ["conflict", "synced"], str(statuses))

        cli = [str(PY), "-B", str(SRC / "cli.py")]

        def call_cli(*args):
            p = subprocess.run([*cli, *args], env=env, capture_output=True, encoding="utf-8", timeout=10)
            return p.returncode, json.loads(p.stdout)

        subprocess.run([str(PY), "-B", "-c", """
from datetime import datetime, timezone
import projects
from store import Store

s = Store()
s.checkpoint_draft('shared', {'baseline': 'stable rule ' * 250, 'goal': 'confirmed draft', 'next': ['first follow-up'],
    'validation': ['fixture passed'], 'files': ['legacy-path.md'],
    'source_refs': [{'session_id': 'source-session', 'seq': 17}]}, session_id='source-session')
s.put_handoff('工作区', 'workspace-level handoff')
now = datetime.now(timezone.utc).isoformat()
s.upsert_session('unverified-session', project='shared', cwd='default-workspace', started_at=now)
s.upsert_session('verified-session', project='manual', cwd=str(projects.project_dir('manual')), started_at=now)
s._conn.close()
"""], cwd=SRC, env=env, check=True, capture_output=True, timeout=10)

        previous = call_tool("handoff_get", project="shared")["structuredContent"]
        checkpoint_before = call_tool("checkpoint_get", project="shared")["content"]
        target.write_text(previous["markdown"] + "\n人工补充的新内容\n", encoding="utf-8")
        current = call_tool("handoff_get", project="shared")["structuredContent"]
        for stale_revision in ([], ["--expected-revision", previous["revision"]]):
            code, result = call_cli("draft", "--project", "shared", "--promote", *stale_revision)
            check("CLI 采纳缺少或使用旧版本时保留看板、状态和草稿", code == 1
                  and result["publication"]["status"] == "conflict"
                  and call_tool("handoff_get", project="shared")["structuredContent"] == current
                  and call_tool("checkpoint_get", project="shared")["content"] == checkpoint_before)
        code, result = call_cli("draft", "--project", "shared", "--promote", "--expected-revision", current["revision"])
        check("CLI 采纳遇外部编辑托管看板时默认拦截并保留人工补充", code == 1
              and result["publication"]["status"] == "conflict"
              and call_tool("handoff_get", project="shared")["structuredContent"] == current
              and call_tool("checkpoint_get", project="shared")["content"] == checkpoint_before)
        code, result = call_cli("draft", "--project", "shared", "--promote", "--expected-revision", current["revision"], "--realign")
        check("CLI 带当前版本及 --realign 采纳草稿", code == 0 and result["publication"]["status"] == "synced")
        card = call_tool("handoff_pack", project="shared")["content"][0]["text"]
        check("下一会话只读卡片也能得到待办、验收、旧格式路径和事件指针", all(x in card for x in (
            "first follow-up", "fixture passed", "legacy-path.md", "session_id=source-session", "seq=17")))
        check("包不建议恢复未核验归属的会话", "unverified-session" not in card)

        stdio_request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "handoff_pack", "arguments": {"project": "shared", "budget_tokens": 180},
        }}
        stdio = subprocess.run([str(PY), "-B", str(SRC / "server.py")], env=env,
                               input=json.dumps(stdio_request) + "\n", capture_output=True,
                               encoding="utf-8", timeout=10, check=True)
        compact = json.loads(stdio.stdout)["result"]["content"][0]["text"]
        check("独立 stdio 客户端在小预算内接续 HTTP/CLI 的内容", all(x in compact for x in (
            "confirmed draft", "first follow-up", "fixture passed", "基线 v")), compact)

        child_dir = manual / "src"
        child_dir.mkdir()
        _, hit = call_cli("hook", "--cwd", str(child_dir), "--text", "Compare shared before starting")
        _, fallback = call_cli("hook", "--cwd", "default-workspace", "--text", "Compare shared before starting")
        check("自动交接以真实项目目录为准", hit["matched"] and hit["project"] == "manual")
        check("真实目录所属项目仍可推荐恢复会话", "verified-session" in hit["resume"])
        check("目录无项目映射时使用工作区卡", fallback["matched"] and fallback["project"] == "工作区")
        _, overview = call_cli("overview")
        manual_card = next(p for p in overview["projects"] if p["project"] == "manual")
        check("面板总览可见只有 Markdown 的手工卡", manual_card["handoff"]["preview"] == "# 手工看板")

        skipped = call_tool("checkpoint_put", project="manual", goal="只保留在库里的草稿")
        read = call_tool("handoff_get", project="manual")["structuredContent"]
        check("明确回报手工看板跳过，读取仍以文件为准",
              skipped["structuredContent"]["publication"]["status"] == "manual"
              and read["markdown"] == "# 手工看板\n")

        code, batch = post(port, [
            {"jsonrpc": "2.0", "id": 4, "method": "ping"},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
        ])
        check("批量请求返回两条", code == 200 and len(batch) == 2, f"{code} {len(batch) if isinstance(batch, list) else batch}")

        print("\n== 错误处理 ==")
        code, bad = post(port, "not-json-but-valid")
        check("非对象 JSON-RPC → 400", code == 400, str(code))

        raw_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp", data=b"{not json",
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(raw_req, timeout=5) as r:
                raw_code = r.status
        except urllib.error.HTTPError as e:
            raw_code = e.code
        check("非 JSON 字节 → 400", raw_code == 400, str(raw_code))

        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/nope", timeout=5) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        check("未知路径 404", code == 404, str(code))

        test_live_cross_site(port)
        test_bearer(env, tmp)

        print(f"\n结果: {PASS} 通过, {FAIL} 失败")
        return 0 if FAIL == 0 else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
