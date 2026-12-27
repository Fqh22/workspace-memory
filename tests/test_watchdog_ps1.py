"""Real PowerShell execution tests for health-watch.ps1 and start-service.ps1."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = ROOT.parent
SVC_DIR = WORKSPACE_ROOT / "_services" / "workspace-memory"
WATCH_PS1 = SVC_DIR / "health-watch.ps1"
START_PS1 = SVC_DIR / "start-service.ps1"
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import importlib  # noqa: E402
import pytest  # noqa: E402
import paths as paths_mod  # noqa: E402
import projects as projects_mod  # noqa: E402
from store import Store  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.name != "nt" or not WATCH_PS1.is_file() or not START_PS1.is_file(),
    reason="Windows local _services watchdog scripts not present",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_mock_server(health_ok: bool = True):
    received_hooks: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/healthz":
                raw = json.dumps({"ok": health_ok, "version": "1.4.1", "server": "workspace-memory"}).encode("utf-8")
                self.send_response(200 if health_ok else 503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8", errors="replace")
            try:
                data = json.loads(raw)
            except ValueError:
                data = {"raw": raw}
            received_hooks.append(data)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, fmt, *args):
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, httpd.server_address[1], received_hooks


def _make_isolated_env(tmp_path: Path, webhook_url: str = "") -> tuple[dict[str, str], Path, Path]:
    data_dir = tmp_path / "data"
    proj_dir = tmp_path / "ws"
    (proj_dir / "wproj").mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "watch.db"
    env = os.environ.copy()
    env.update({
        "WORKSPACE_MEMORY_DATA": str(data_dir),
        "DSH_RAG_DATA": str(data_dir),
        "WORKSPACE_MEMORY_DB": str(db_path),
        "DSH_RAG_DB": str(db_path),
        "WORKSPACE_MEMORY_PROJECTS_ROOT": str(proj_dir),
        "DSH_RAG_PROJECTS_ROOT": str(proj_dir),
        "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(tmp_path / "handoffs"),
        "DSH_RAG_HANDOFFS_ROOT": str(tmp_path / "handoffs"),
        "WORKSPACE_MEMORY_LOG_DIR": str(tmp_path / "svc-logs"),
        "DSH_RAG_LOG_DIR": str(tmp_path / "svc-logs"),
        "WORKSPACE_MEMORY_EMBED": "off",
        "DSH_RAG_EMBED": "off",
        "WORKSPACE_MEMORY_DOCTOR_DSH": "0",
        "DSH_RAG_DOCTOR_DSH": "0",
        "WORKSPACE_MEMORY_LANG": "zh",
        "DSH_RAG_LANG": "zh",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    if webhook_url:
        env["WORKSPACE_MEMORY_ALERT_WEBHOOK"] = webhook_url
    else:
        env.pop("WORKSPACE_MEMORY_ALERT_WEBHOOK", None)
        env.pop("FEISHU_WEBHOOK_URL", None)
    return env, db_path, proj_dir


def _run_watch(port: int, err_log: Path, watch_log_dir: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    out_file = err_log.parent / f".watch-{port}-out.txt"
    err_file = err_log.parent / f".watch-{port}-err.txt"
    with out_file.open("w", encoding="utf-8") as fout, err_file.open("w", encoding="utf-8") as ferr:
        proc = subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(WATCH_PS1),
                "-Once",
                "-BindHost", "127.0.0.1",
                "-Port", str(port),
                "-ErrorsLogPath", str(err_log),
                "-WatchLogDir", str(watch_log_dir),
                "-SkipToast",
                "-SkipScheduledTask",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=fout,
            stderr=ferr,
            timeout=30,
        )
    stdout = out_file.read_text(encoding="utf-8", errors="replace") if out_file.exists() else ""
    stderr = err_file.read_text(encoding="utf-8", errors="replace") if err_file.exists() else ""
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def _seed_clean_db(db_path: Path, proj_dir: Path, monkeypatch, *, corrupt_dup: bool = False) -> None:
    monkeypatch.setenv("WORKSPACE_MEMORY_DATA", str(db_path.parent))
    monkeypatch.setenv("DSH_RAG_DATA", str(db_path.parent))
    monkeypatch.setenv("WORKSPACE_MEMORY_PROJECTS_ROOT", str(proj_dir))
    monkeypatch.setenv("DSH_RAG_PROJECTS_ROOT", str(proj_dir))
    monkeypatch.setenv("WORKSPACE_MEMORY_EMBED", "off")
    importlib.reload(paths_mod)
    importlib.reload(projects_mod)
    s = Store(db_path)
    try:
        # Seed an orphan project warning (should stay silent in health-watch!)
        s.remember("ghost-proj", "fact", "孤儿提醒测试", "正文")
        if corrupt_dup:
            s._conn.execute("DROP INDEX IF EXISTS uniq_mem_active_singleton")
            s.remember("wproj", "handoff", "交接卡", "活跃卡 1", status="active", source="s1")
            s.remember("wproj", "handoff", "交接卡", "活跃卡 2", status="active", source="s2")
            s._conn.commit()
    finally:
        s.close()


def test_watchdog_healthy_silent_even_with_doctor_warning(tmp_path: Path, monkeypatch):
    httpd, port, hooks = _start_mock_server(health_ok=True)
    try:
        env, db_path, proj_dir = _make_isolated_env(tmp_path, webhook_url=f"http://127.0.0.1:{port}/hook")
        _seed_clean_db(db_path, proj_dir, monkeypatch, corrupt_dup=False)
        err_log = tmp_path / "errors.log"
        err_log.write_text("", encoding="utf-8")
        log_dir = tmp_path / "watchlogs"

        res = _run_watch(port, err_log, log_dir, env)
        assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
        assert "HEALTHY" in res.stdout
        assert hooks == []
        assert not (log_dir / "health-watch.log").exists()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_watchdog_errors_log_scrub_watermark_and_rotation(tmp_path: Path, monkeypatch):
    httpd, port, hooks = _start_mock_server(health_ok=True)
    try:
        env, db_path, proj_dir = _make_isolated_env(tmp_path, webhook_url=f"http://127.0.0.1:{port}/hook")
        _seed_clean_db(db_path, proj_dir, monkeypatch, corrupt_dup=False)
        err_log = tmp_path / "errors.log"
        log_dir = tmp_path / "watchlogs"

        secret_sk = "sk-" + "1234567890" + "abcdefghijklmnop"
        secret_bearer = "secretValue" + "XYZ123"
        err_log.write_text(f"2026-12-25 ERROR boom {secret_sk} Bearer {secret_bearer}\n", encoding="utf-8")

        r1 = _run_watch(port, err_log, log_dir, env)
        assert r1.returncode == 1, f"stdout={r1.stdout}\nstderr={r1.stderr}"
        assert len(hooks) == 1
        assert hooks[0].get("msg_type") == "text"
        hook_text = hooks[0]["content"]["text"]
        assert "errors.log grew" in hook_text
        assert secret_sk not in hook_text
        assert secret_bearer not in hook_text
        assert "[REDACTED" in hook_text

        wlog = (log_dir / "health-watch.log").read_text(encoding="utf-8")
        assert secret_sk not in wlog and secret_bearer not in wlog

        # Second run with no new bytes -> silent (watermark deduplication)
        r2 = _run_watch(port, err_log, log_dir, env)
        assert r2.returncode == 0, f"stdout={r2.stdout}\nstderr={r2.stderr}"
        assert len(hooks) == 1

        # Simulate log rotation (smaller file with a new error line) -> alerts again
        err_log.write_text("ERR2\n", encoding="utf-8")
        r3 = _run_watch(port, err_log, log_dir, env)
        assert r3.returncode == 1, f"stdout={r3.stdout}\nstderr={r3.stderr}"
        assert len(hooks) == 2
        assert "ERR2" in hooks[1]["content"]["text"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_watchdog_doctor_error_preserves_utf8_chinese(tmp_path: Path, monkeypatch):
    httpd, port, hooks = _start_mock_server(health_ok=True)
    try:
        env, db_path, proj_dir = _make_isolated_env(tmp_path, webhook_url=f"http://127.0.0.1:{port}/hook")
        _seed_clean_db(db_path, proj_dir, monkeypatch, corrupt_dup=True)
        err_log = tmp_path / "errors.log"
        err_log.write_text("", encoding="utf-8")
        log_dir = tmp_path / "watchlogs"

        res = _run_watch(port, err_log, log_dir, env)
        assert res.returncode == 1, f"stdout={res.stdout}\nstderr={res.stderr}"
        assert len(hooks) == 1
        hook_text = hooks[0]["content"]["text"]
        assert "活跃状态唯一性" in hook_text
        assert "重复活跃记录" in hook_text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_watchdog_auto_restarts_down_service_on_ephemeral_port(tmp_path: Path, monkeypatch):
    hook_httpd, hook_port, hooks = _start_mock_server(health_ok=True)
    ephem_port = _free_port()
    assert ephem_port != 8765
    env, db_path, proj_dir = _make_isolated_env(tmp_path, webhook_url=f"http://127.0.0.1:{hook_port}/hook")
    _seed_clean_db(db_path, proj_dir, monkeypatch, corrupt_dup=False)
    err_log = tmp_path / "errors.log"
    err_log.write_text("", encoding="utf-8")
    log_dir = tmp_path / "watchlogs"
    pid_file = SVC_DIR / f"service-{ephem_port}.pid"
    try:
        res = _run_watch(ephem_port, err_log, log_dir, env)
        assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
        assert len(hooks) == 1
        assert "auto-restarted" in hooks[0]["content"]["text"]
        assert pid_file.exists(), "expected port-scoped pid file instead of overwriting service.pid"
    finally:
        subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(START_PS1), "-Stop", "-Port", str(ephem_port),
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if pid_file.exists():
            pid_file.unlink(missing_ok=True)
        hook_httpd.shutdown()
        hook_httpd.server_close()


def test_start_service_foreground_propagates_nonzero_exit(tmp_path: Path):
    # Invalid port (-Port 99999) forces server.py to exit non-zero in foreground mode
    env, _db, _proj = _make_isolated_env(tmp_path)
    res = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(START_PS1), "-BindHost", "127.0.0.1", "-Port", "99999",
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert res.returncode != 0, f"expected non-zero exit from foreground crash, got {res.returncode}: {res.stdout}\n{res.stderr}"


def test_watchdog_alerts_when_doctor_returns_ok_false(tmp_path: Path):
    httpd, port, hooks = _start_mock_server(health_ok=True)
    try:
        env, _db_path, _proj_dir = _make_isolated_env(tmp_path, webhook_url=f"http://127.0.0.1:{port}/hook")
        fake_cli = tmp_path / "fake_cli.py"
        fake_cli.write_text(
            "import json, sys\nprint(json.dumps({'ok': False, 'error': 'simulated corrupt db'}))\nsys.exit(1)\n",
            encoding="utf-8",
        )
        err_log = tmp_path / "errors.log"
        err_log.write_text("", encoding="utf-8")
        log_dir = tmp_path / "watchlogs"
        out_file = tmp_path / ".fake-out.txt"
        err_file = tmp_path / ".fake-err.txt"
        with out_file.open("w", encoding="utf-8") as fout, err_file.open("w", encoding="utf-8") as ferr:
            proc = subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(WATCH_PS1),
                    "-Once", "-BindHost", "127.0.0.1", "-Port", str(port),
                    "-CliScriptPath", str(fake_cli),
                    "-ErrorsLogPath", str(err_log),
                    "-WatchLogDir", str(log_dir),
                    "-SkipToast", "-SkipScheduledTask",
                ],
                env=env, stdin=subprocess.DEVNULL, stdout=fout, stderr=ferr, timeout=30,
            )
        assert proc.returncode == 1
        assert len(hooks) == 1
        text = hooks[0]["content"]["text"]
        assert "doctor failed" in text and "simulated corrupt db" in text
    finally:
        httpd.shutdown()
        httpd.server_close()
