"""workspace-memory MCP server（stdio + 无状态 Streamable HTTP，JSON-RPC 2.0）。

铁律：stdout 只能输出协议 JSON，任何日志走 stderr。
工具声明在 mcp_schemas.py，业务处理器在 mcp_tools.py，HTTP 传输在 transport_http.py。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from loguru import logger

import envcfg
import mcp_schemas
import mcp_tools
import paths
import projects as projects_mod
import transport_http
from mcp_schemas import (
    DEFAULT_PROTOCOL,
    PROMPTS,
    RESOURCE_TEMPLATES,
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    TOOLS,
    resolve_tool_profile,
)
from mcp_tools import err as _err
from store import DB_PATH, Store

# Keep the historical module attributes for embedders importing the old server API.
CORE_TOOL_NAMES = mcp_schemas.CORE_TOOL_NAMES
HANDOFF_REVISION_SCHEMA = mcp_schemas.HANDOFF_REVISION_SCHEMA
_fmt_memory = mcp_tools.fmt_memory
_ok = mcp_tools.ok
_publish_result = mcp_tools.publish_result
_resolve_project_arg = mcp_tools.resolve_project_arg
_resolve_worktree_dir = mcp_tools.resolve_worktree_dir
_tracked_files_from_cp = mcp_tools.tracked_files_from_cp

ACTIVE_TOOL_PROFILE = "full"
TRANSPORT = "stdio"


def _visible_tools() -> list[dict[str, Any]]:
    return mcp_schemas.visible_tools(ACTIVE_TOOL_PROFILE, TOOLS)


def _code_rev() -> str:
    """这个进程启动时磁盘上是哪个 commit。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(Path(__file__).resolve().parent.parent),
             "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return (out.stdout or "").strip() or "?"
    except Exception:  # noqa: BLE001
        return "?"


def _src_digest() -> str:
    """`src/` 的内容摘要——判「进程加载的代码」是否等于「磁盘上的代码」。

    与 scripts/session_census.py::_src_digest 必须逐字同口径。
    """
    def _digestable(p: Path) -> bool:
        return not (
            "__pycache__" in p.parts
            or p.suffix == ".pyc"
            or ".bak" in p.name
        )

    try:
        root = Path(__file__).resolve().parent
        if not root.is_dir():
            return "?"
        h = hashlib.sha256()
        if root.name in {"site-packages", "dist-packages"}:
            from importlib.metadata import files as installed_files

            files = sorted(root / f for f in installed_files("workspace-memory") or ()
                           if f.suffix == ".py" and ".." not in f.parts)
        else:
            files = sorted(p for p in root.rglob("*") if p.is_file() and _digestable(p))
        for p in files:
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
        return h.hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return "?"


CODE_REV = _code_rev()
SRC_DIGEST = _src_digest()
SERVER_PID = os.getpid()
SERVER_STARTED = int(time.time())

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")

store: Store | None = None

_LOG_DIR = paths.DATA_ROOT / "logs" if envcfg.get("DATA") else paths.REPO_ROOT / "logs"
_LOG_FILE = _LOG_DIR / "mcp.log"
_ERROR_LOG_FILE = _LOG_DIR / "errors.log"


def _configure_logging() -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        format="[workspace-memory] {message}",
        colorize=False,
        enqueue=False,
        backtrace=False,
        diagnose=False,
    )
    for target, level in ((_LOG_FILE, "INFO"), (_ERROR_LOG_FILE, "WARNING")):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            logger.add(
                str(target),
                level=level,
                format="{time:YYYY-MM-DDTHH:mm:ssZ}  {message}",
                rotation="2 MB",
                retention=3,
                encoding="utf-8",
                delay=True,
                enqueue=False,
                backtrace=False,
                diagnose=False,
            )
        except (OSError, UnicodeError):
            pass


_configure_logging()


def close_logging() -> None:
    logger.remove()


def log(msg: str) -> None:
    text = str(msg)
    low = text.lower()
    try:
        if "Traceback" in text or "status=error" in text or low.startswith("error"):
            logger.error("{}", text)
        elif low.startswith("warning:") or "status=conflict" in text or "forbidden" in low:
            logger.warning("{}", text)
        else:
            logger.info("{}", text)
    except (OSError, UnicodeError):
        print(f"[workspace-memory] {text}", file=sys.stderr, flush=True)


def _runtime_info() -> dict[str, Any]:
    return {
        "pid": SERVER_PID,
        "code_rev": CODE_REV,
        "src_digest": SRC_DIGEST,
        "started_at": SERVER_STARTED,
        "db_path": DB_PATH,
        "transport": TRANSPORT,
    }


HANDLERS = mcp_tools.make_handlers(
    get_store=lambda: store,
    get_runtime=_runtime_info,
    log_fn=log,
)

PROTOCOL_HANDLERS = mcp_tools.make_protocol_handlers(
    get_store=lambda: store,
    get_runtime=_runtime_info,
    handlers=HANDLERS,
)

# 兼容既有测试/脚本直接从 server 导入 tool_* 函数
tool_recall = HANDLERS["recall"]
tool_pages_search = HANDLERS["pages_search"]
tool_pages_index = HANDLERS["pages_index"]
tool_remember = HANDLERS["remember"]
tool_handoff_get = HANDLERS["handoff_get"]
tool_handoff_put = HANDLERS["handoff_put"]
tool_handoff_pack = HANDLERS["handoff_pack"]
tool_checkpoint_put = HANDLERS["checkpoint_put"]
tool_checkpoint_get = HANDLERS["checkpoint_get"]
tool_checkpoint_promote = HANDLERS["checkpoint_promote"]
tool_work_claim = HANDLERS["work_claim"]
tool_work_release = HANDLERS["work_release"]
tool_memory_update = HANDLERS["memory_update"]
tool_memory_recent = HANDLERS["memory_recent"]
tool_memory_stats = HANDLERS["memory_stats"]
tool_cache_stats = HANDLERS["cache_stats"]
tool_doctor = HANDLERS["doctor"]
tool_cleanup = HANDLERS["cleanup"]
tool_archive_sessions = HANDLERS["archive_sessions"]


# --------------------------------------------------------------- JSON-RPC
def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def dispatch(req: dict[str, Any]) -> dict[str, Any] | None:
    """处理一条 JSON-RPC 请求，返回响应对象；通知返回 None。"""
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        client_version = params.get("protocolVersion") or DEFAULT_PROTOCOL
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": client_version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (SERVER_INSTRUCTIONS if ACTIVE_TOOL_PROFILE != "lite" else
                                 "Start with handoff_pack. Use checkpoint_put with expected_revision to save progress. "
                                 "Use remember and recall for path-specific decisions."),
            },
        }

    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": _visible_tools()}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"prompts": PROMPTS}}

    if method == "prompts/get":
        zh = envcfg.lang() == "zh"
        name = params.get("name") or ""
        try:
            res = PROTOCOL_HANDLERS["prompts_get"](name, params.get("arguments") or {})
        except KeyError:
            msg = f"未知提示词: {name}" if zh else f"Unknown prompt: {name}"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": msg}}
        return {"jsonrpc": "2.0", "id": rid, "result": res}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resources": PROTOCOL_HANDLERS["resources_list"]()}}

    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resourceTemplates": RESOURCE_TEMPLATES}}

    if method == "resources/read":
        zh = envcfg.lang() == "zh"
        uri = params.get("uri")
        if not uri or not isinstance(uri, str):
            msg = "缺少有效的 uri 参数" if zh else "Missing or invalid uri parameter"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": msg}}
        try:
            res = PROTOCOL_HANDLERS["resources_read"](uri)
        except ValueError as exc:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(exc)}}
        except LookupError as exc:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": str(exc)}}
        return {"jsonrpc": "2.0", "id": rid, "result": res}

    if method == "tools/call":
        zh = envcfg.lang() == "zh"
        name = params.get("name")
        args = params.get("arguments") or {}
        if ACTIVE_TOOL_PROFILE != "full" and name not in {t["name"] for t in _visible_tools()}:
            msg = (
                f"工具在当前模式({ACTIVE_TOOL_PROFILE})未启用: {name}"
                if zh else f"Tool not enabled in profile '{ACTIVE_TOOL_PROFILE}': {name}"
            )
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": msg}}
        handler = HANDLERS.get(name)
        if handler is None:
            msg = f"未知工具: {name}" if zh else f"Unknown tool: {name}"
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": msg}}
        t0 = time.monotonic()
        try:
            result = handler(args)
        except projects_mod.HandoffConflict as exc:
            if store is not None:
                store.rollback()
            cur_rev = ""
            proj = _resolve_project_arg(args)
            if proj and store is not None:
                try:
                    _, cur_rev = store.published_handoff(proj)
                except Exception:  # noqa: BLE001
                    cur_rev = ""
            code = getattr(exc, "code", "")
            diffs = getattr(exc, "diffs", None) or {}
            conflicts = getattr(exc, "conflicts", None) or ["validation", "done", "next", "files"]
            diff_lines = ""
            if diffs:
                parts = []
                for field, entry in diffs.items():
                    parts.append(
                        f"  - {field}: current={json.dumps(entry.get('current'), ensure_ascii=False)} | "
                        f"incoming={json.dumps(entry.get('incoming'), ensure_ascii=False)}"
                    )
                diff_lines = "\n" + ("\n".join(parts))
            if code == "disk_drifted":
                hint = str(exc)
            else:
                hint = (
                    f"{exc}{diff_lines}\n冲突合并提示：请先重读看板（当前 expected_revision={cur_rev or '请重读'}），"
                    "务必合并保留另一位 Agent 刚写入的 validation / done 条目，不要整段覆盖后重试。"
                    if zh else
                    f"{exc}{diff_lines}\nMerge hint: re-read the handoff (current expected_revision={cur_rev or 're-read'}) "
                    "and preserve the other agent's validation / done items before retrying."
                )
            sc: dict[str, Any] = {
                "publication": {"status": "conflict", "current_revision": cur_rev},
                "merge_fields": conflicts,
            }
            if code:
                sc["code"] = code
            if diffs:
                sc["conflict_diffs"] = diffs
            result = {
                **_err(hint),
                "structuredContent": sc,
            }
        except Exception as exc:  # noqa: BLE001
            log(traceback.format_exc())
            if store is not None:
                store.rollback()
            result = _err(
                f"工具执行失败: {type(exc).__name__}: {exc}"
                if zh else f"Tool execution failed: {type(exc).__name__}: {exc}"
            )
        ms = int((time.monotonic() - t0) * 1000)
        sc_data = result.get("structuredContent") if isinstance(result, dict) else None
        pub_status = (sc_data or {}).get("publication", {}).get("status") if isinstance(sc_data, dict) else None
        status_lbl = pub_status or ("error" if (isinstance(result, dict) and result.get("isError")) else "ok")
        proj_lbl = _resolve_project_arg(args) or "-"
        log(f"call tool={name} project={proj_lbl} status={status_lbl} ms={ms}")
        if name in ("checkpoint_put", "handoff_put", "checkpoint_promote") and store is not None:
            try:
                from wm_hooks import record_publication

                data = result.get("structuredContent", {})
                status = data.get("publication", {}).get("status")
                project = _resolve_project_arg(args)
                if project and status:
                    record_publication(store.db_path, store.normalize_project(project), status, bool(data.get("auto_merged")))
            except Exception:  # noqa: BLE001
                pass  # Optional local counters must never change a completed write's response.
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    if rid is not None:
        msg = f"未实现的方法: {method}" if envcfg.lang() == "zh" else f"Method not implemented: {method}"
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": msg}}
    return None


def handle(req: dict[str, Any]) -> None:
    """stdio 通道：写回一行响应。"""
    resp = dispatch(req)
    if resp is not None:
        send(resp)


def _start_wal_maintainer() -> None:
    def loop() -> None:
        while True:
            time.sleep(600)
            if store is None:
                continue
            try:
                store.wal_checkpoint("PASSIVE")
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=loop, name="wm-wal-checkpoint", daemon=True).start()


def serve_http(host: str, port: int) -> None:
    _start_wal_maintainer()
    transport_http.serve_http(
        host,
        port,
        dispatch_fn=dispatch,
        health_fn=lambda: {
            "ok": True,
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "profile": ACTIVE_TOOL_PROFILE,
            "db": str(DB_PATH),
            "store_id": store.store_id() if store else "",
        },
        log_fn=log,
    )


def _startup_archive() -> None:
    """启动时补一次会话归档（仅在显式设 DSH_RAG_STARTUP_ARCHIVE=1 时开启）。"""
    import threading
    import time as _time

    def work() -> None:
        _time.sleep(8)
        try:
            import archive

            state = paths.WATCH_STATE
            cutoff = None
            if state.is_file():
                try:
                    cutoff = float(json.loads(state.read_text(encoding="utf-8"))["archive_from"])
                except Exception:  # noqa: BLE001
                    cutoff = None
            msg = archive.run(store=store, limit=10, min_mtime=cutoff)
            log(f"startup archive: {msg}")
        except Exception:  # noqa: BLE001
            log("startup archive failed: " + traceback.format_exc().replace("\n", " | "))

    threading.Thread(target=work, name="dsh-rag-startup-archive", daemon=True).start()


def _warn_missing_vectors() -> None:
    try:
        import embed as embed_mod

        if embed_mod.BACKEND == "off":
            return
        miss = store.missing_vectors(embed_mod.MODEL_NAME)  # type: ignore[union-attr]
        if miss:
            log(
                f"warning: {len(miss)} active memory record(s) are missing vectors for {embed_mod.MODEL_NAME}; "
                "semantic recall may miss them. Run: python scripts/backfill_vectors.py"
            )
    except Exception:  # noqa: BLE001
        log("missing-vector check failed:\n" + traceback.format_exc())


_http_addr = transport_http.parse_http_addr


def main() -> None:
    global store, ACTIVE_TOOL_PROFILE, TRANSPORT

    log(f"process start pid={os.getpid()} cwd={os.getcwd()}")
    try:
        store = Store()
    except Exception as exc:
        log(f"Store initialization failed: {exc}")
        raise
    log(f"ready, db={DB_PATH}")
    _warn_missing_vectors()
    if envcfg.get("STARTUP_ARCHIVE", "0") == "1":
        _startup_archive()

    addr = _http_addr(sys.argv[1:])
    TRANSPORT = "http" if addr else "stdio"
    if addr:
        ACTIVE_TOOL_PROFILE = resolve_tool_profile("http")
        host, _, port_s = addr.rpartition(":")
        try:
            port = int(port_s)
        except ValueError:
            log(f"Invalid --http address: {addr} (example: --http 127.0.0.1:8765)")
            raise SystemExit(2)
        host = host or "127.0.0.1"
        if host not in ("127.0.0.1", "localhost", "::1"):
            if envcfg.get("TOKEN"):
                log(
                    f"warning: HTTP bound to non-loopback address {host} (Bearer token configured). "
                    "Prefer a TLS reverse proxy with a loopback upstream Host for remote access."
                )
            else:
                log(
                    f"warning: HTTP bound to non-loopback address {host} without a Bearer token. "
                    "Non-loopback Host headers will be rejected; bind loopback or set WORKSPACE_MEMORY_TOKEN behind TLS."
                )
        serve_http(host, port)
        return

    ACTIVE_TOOL_PROFILE = resolve_tool_profile("stdio")

    for line in sys.stdin:
        line = line.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            log(f"Invalid JSON: {line[:200]}")
            continue
        try:
            if isinstance(req, list):
                for r in req:
                    handle(r)
            else:
                if req.get("method") == "initialize":
                    log("received initialize")
                handle(req)
        except Exception:  # noqa: BLE001
            log(traceback.format_exc())
            if store is not None:
                store.rollback()


if __name__ == "__main__":
    main()
