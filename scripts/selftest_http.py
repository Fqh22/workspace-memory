"""HTTP 传输自测（P4）：stateless JSON-RPC over POST。

验证 stdio 之外的第二个传输层能用，且和 stdio 共用同一份 `dispatch`：
如果两条通道各写一份分派逻辑，迟早出现「stdio 能跑、HTTP 少个分支」。

跑法：.venv\\Scripts\\python.exe scripts\\selftest_http.py
"""
from __future__ import annotations

import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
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


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="dshrag-http-"))
    project = tmp / "projects" / "shared"
    project.mkdir(parents=True)
    manual = project.parent / "manual"
    manual.mkdir()
    (manual / "HANDOFF.md").write_bytes("# 手工看板\n".encode("utf-8"))
    port = free_port()
    env = dict(os.environ)
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(SRC),
        "DSH_RAG_DB": str(tmp / "http.db"),
        "DSH_RAG_DATA": str(tmp),
        "DSH_RAG_PROJECTS_ROOT": str(tmp / "projects"),
        "DSH_RAG_HANDOFFS_ROOT": str(tmp / "handoffs"),
        "DSH_RAG_EMBED": "off",
        "DSH_RAG_STARTUP_ARCHIVE": "0",
    })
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
        check("CLI 带当前版本采纳草稿", code == 0 and result["publication"]["status"] == "synced")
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
