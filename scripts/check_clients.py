"""多客户端 Workspace Memory 接入与运行态一键体检（给人看的离线诊断脚本，不占 AI 上下文）。

用法：
    python scripts/check_clients.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import paths  # noqa: E402
import projects as projects_mod  # noqa: E402

DEFAULT_URL = os.environ.get("WORKSPACE_MEMORY_URL", "http://127.0.0.1:8765")


def check_http_service(base_url: str) -> tuple[bool, str]:
    health_url = base_url.rstrip("/") + "/healthz"
    headers = {}
    token = (
        os.environ.get("WORKSPACE_MEMORY_TOKEN") or os.environ.get("DSH_RAG_TOKEN") or ""
    ).strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(health_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("ok"):
            return True, (
                f"在线 ({data.get('server')} v{data.get('version')} · "
                f"profile={data.get('profile', '?')} · db={data.get('db')})"
            )
        return False, f"返回异常: {data}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"未启动或不可达 ({exc})"


def check_json_mcp(path: Path, label: str) -> tuple[str, str]:
    if not path.is_file():
        return "skip", f"未找到配置 ({path})"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "warn", f"配置解析失败 ({exc})"
    servers = data.get("mcpServers") or {}
    for key, cfg in servers.items():
        if "memory" in key.lower() or "rag" in key.lower():
            if isinstance(cfg, dict):
                if cfg.get("disabled"):
                    return "warn", f"已登记 `{key}` 但处于 disabled 状态"
                target = cfg.get("url") or cfg.get("command") or "已配置"
                return "ok", f"已接入 `{key}` -> {target}"
    return "warn", f"未接入 workspace-memory（当前 MCP: {', '.join(servers.keys()) or '无'}）"


def check_toml_mcp(path: Path, label: str) -> tuple[str, str]:
    if not path.is_file():
        return "skip", f"未找到配置 ({path})"
    try:
        txt = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return "warn", f"读取失败 ({exc})"
    headers = re.findall(r"^\[mcp_servers\.([^\]]+)\]", txt, re.M)
    matched = [h for h in headers if "memory" in h.lower() or "rag" in h.lower()]
    if matched:
        has_http = "8765" in txt
        mode = "HTTP 8765" if has_http else "自定义/stdio"
        return "ok", f"已接入 `{matched[0]}` ({mode})"
    return "warn", f"未接入 workspace-memory（当前 MCP: {', '.join(headers) or '无'}）"


def check_dsh(home: Path) -> tuple[str, str]:
    dsh_dir = home / ".dsh"
    if not dsh_dir.is_dir():
        return "skip", "未安装或未发现 ~/.dsh"
    patches = list(dsh_dir.rglob("cordis.patch.yml"))
    for p in patches:
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if "dsh-rag" in txt or "workspace-memory" in txt:
                return "ok", f"已通过 stdio/面板接入（{p.parent.name}，默认保留 full 工具集）"
        except OSError:
            continue
    return "warn", "发现 ~/.dsh，但未在 cordis.patch.yml 中找到 dsh-rag/workspace-memory 接入"


def check_workbuddy(workspace_root: Path) -> tuple[str, str]:
    wb = workspace_root / ".workbuddy"
    if not wb.is_dir():
        return "skip", "工作区未发现 .workbuddy 目录"
    return "ok", "已发现 .workbuddy（支持直连 HTTP 8765 MCP 或直接读写项目 HANDOFF.md）"


def check_registry() -> list[tuple[str, str, str]]:
    reg_file = projects_mod.REGISTRY_FILE
    if not reg_file.is_file():
        return [("skip", "project-registry.json", "未配置非顶层项目映射")]
    try:
        raw = json.loads(reg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [("warn", "project-registry.json", f"解析失败: {exc}")]
    valid = projects_mod.registry()
    rows: list[tuple[str, str, str]] = []
    if isinstance(raw, dict):
        for name, rel in raw.items():
            if name in valid:
                rows.append(("ok", name, str(valid[name])))
            else:
                rows.append(("warn", str(name), f"路径无效或超出允许根目录: {rel}"))
    return rows


def main() -> int:
    home = Path.home()
    icons = {"ok": "✓", "warn": "!", "skip": "-"}
    warns = 0

    print("== 1. 本地常驻 HTTP 服务 ==")
    ok_http, http_msg = check_http_service(DEFAULT_URL)
    print(f"  {icons['ok' if ok_http else 'warn']} {DEFAULT_URL}/mcp : {http_msg}")
    if not ok_http:
        warns += 1

    print("\n== 2. 多客户端接入状态（只读检查，不读取任何凭证） ==")
    clients = [
        ("Antigravity (agy)", check_json_mcp(home / ".gemini" / "config" / "mcp_config.json", "Antigravity")),
        ("Codex (GPT)", check_toml_mcp(home / ".codex" / "config.toml", "Codex")),
        ("Grok Build", check_toml_mcp(home / ".grok" / "config.toml", "Grok")),
        ("DSH", check_dsh(home)),
        ("WorkBuddy", check_workbuddy(paths.PROJECTS_ROOT)),
    ]
    for name, (level, msg) in clients:
        print(f"  {icons[level]} {name:<18} : {msg}")
        if level == "warn":
            warns += 1

    print("\n== 3. 非顶层项目路径注册表 ==")
    for level, name, msg in check_registry():
        print(f"  {icons[level]} {name:<22} : {msg}")
        if level == "warn":
            warns += 1

    print(f"\n体检完成：{'全部正常' if warns == 0 else f'发现 {warns} 项提醒'}。")
    return 0 if warns == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
