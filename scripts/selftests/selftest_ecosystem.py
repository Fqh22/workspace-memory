"""Ecosystem regression tests: MCP Prompts/Resources, Gemini CLI/OpenCode setup, Skill, badges, manifests."""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
PY = sys.executable
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def clean_env(**extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DSH_RAG_", "WORKSPACE_MEMORY_", "OPENAI_", "GIT_"))
    }
    env["PYTHONPATH"] = str(SRC)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def run_cli(cwd: Path, env: dict[str, str], *args: str, fail: bool = False) -> str:
    res = subprocess.run(
        [PY, "-B", str(SRC / "cli.py"), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=25,
        check=False,
    )
    if fail:
        assert res.returncode != 0, f"expected failure for {args}, got stdout={res.stdout}"
        return res.stderr + res.stdout
    assert res.returncode == 0, f"cli failed {args}: rc={res.returncode}\nstderr={res.stderr}\nstdout={res.stdout}"
    return res.stdout


def run_stdio(cwd: Path, env: dict[str, str], requests: list[dict]) -> list[dict]:
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests)
    res = subprocess.run(
        [PY, "-B", str(SRC / "server.py")],
        cwd=cwd,
        env=env,
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"server failed: {res.stderr}"
    return [json.loads(line) for line in res.stdout.splitlines() if line.strip()]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"missing frontmatter in {path}"
    end = text.index("\n---\n", 4)
    block = text[4:end]
    data: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        k, sep, v = line.partition(":")
        assert sep, f"invalid frontmatter line: {line}"
        data[k.strip()] = v.strip()
    return data


def main() -> int:
    failed = 0

    def check(label: str, fn) -> None:
        nonlocal failed
        try:
            fn()
            print(f"  ✓ {label}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {label}: {type(exc).__name__}: {exc}")

    print("== 1. MCP Prompts & Resources (stdio en/zh + HTTP) ==")

    def t_prompts_and_resources() -> None:
        with tempfile.TemporaryDirectory(prefix="wm-eco-mcp-") as tmp:
            base = Path(tmp).resolve()
            repo = base / "projects" / "demo-app"
            repo.mkdir(parents=True)
            (repo / "README.md").write_text("# Demo App\n", encoding="utf-8")
            (base / "home").mkdir()
            env = clean_env(
                HOME=str(base / "home"),
                USERPROFILE=str(base / "home"),
                CODEX_HOME=str(base / "home/.codex"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(repo.parent),
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_DB=str(base / "data/memory.db"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
                WORKSPACE_MEMORY_EMBED="off",
                WORKSPACE_MEMORY_STARTUP_ARCHIVE="0",
                WORKSPACE_MEMORY_SAVE_LAST_PACK="0",
            )
            run_cli(repo, env, "init", "--goal", "Ship v1.4", "--next", "Verify prompt output")
            run_cli(
                repo,
                env,
                "remember",
                "--project",
                "demo-app",
                "--kind",
                "decision",
                "--title",
                "Idempotency",
                "--content",
                "Always reuse the idempotency key on payment retries.",
                "--path",
                "src/pay*.py",
            )

            # Seeded stdio en checks
            reqs = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "eco-test", "version": "1"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "prompts/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "resume", "arguments": {}}},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "prompts/get",
                    "params": {"name": "handoff", "arguments": {"actor": "cursor"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "prompts/get",
                    "params": {"name": "remember-rule", "arguments": {"path": "src/pay*.py", "topic": "retries"}},
                },
                {"jsonrpc": "2.0", "id": 6, "method": "prompts/get", "params": {"name": "does-not-exist"}},
                {"jsonrpc": "2.0", "id": 7, "method": "resources/templates/list"},
                {"jsonrpc": "2.0", "id": 8, "method": "resources/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "resources/read",
                    "params": {"uri": "workspace-memory://projects/demo-app/handoff"},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "resources/read",
                    "params": {"uri": "workspace-memory://projects/demo-app/pack"},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "resources/read",
                    "params": {"uri": "workspace-memory://projects/demo-app/decisions"},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "resources/read",
                    "params": {"uri": "invalid://foo/bar"},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "resources/read",
                    "params": {"uri": "workspace-memory://projects/demo-app/unknown"},
                },
            ]
            by_id = {r["id"]: r for r in run_stdio(repo, env, reqs)}

            caps = by_id[1]["result"]["capabilities"]
            assert "prompts" in caps and "resources" in caps, caps

            prompt_names = {p["name"] for p in by_id[2]["result"]["prompts"]}
            assert prompt_names == {"resume", "handoff", "remember-rule"}, prompt_names

            resume_txt = by_id[3]["result"]["messages"][0]["content"]["text"]
            assert "Ship v1.4" in resume_txt and "Verify prompt output" in resume_txt, resume_txt
            assert not _CJK_RE.search(resume_txt), resume_txt

            handoff_txt = by_id[4]["result"]["messages"][0]["content"]["text"]
            assert "expected_revision=" in handoff_txt and 'actor="cursor"' in handoff_txt, handoff_txt
            assert not _CJK_RE.search(handoff_txt), handoff_txt

            remember_txt = by_id[5]["result"]["messages"][0]["content"]["text"]
            assert "src/pay*.py" in remember_txt and "retries" in remember_txt, remember_txt
            assert not _CJK_RE.search(remember_txt), remember_txt

            assert by_id[6]["error"]["code"] == -32602, by_id[6]

            templates = by_id[7]["result"]["resourceTemplates"]
            assert len(templates) == 3, templates
            assert {t["uriTemplate"] for t in templates} == {
                "workspace-memory://projects/{project}/handoff",
                "workspace-memory://projects/{project}/pack",
                "workspace-memory://projects/{project}/decisions",
            }

            res_uris = {r["uri"] for r in by_id[8]["result"]["resources"]}
            assert {
                "workspace-memory://projects/demo-app/handoff",
                "workspace-memory://projects/demo-app/pack",
                "workspace-memory://projects/demo-app/decisions",
            } <= res_uris, res_uris

            handoff_res = by_id[9]["result"]["contents"][0]["text"]
            assert "Ship v1.4" in handoff_res, handoff_res

            pack_res = by_id[10]["result"]["contents"][0]["text"]
            assert "Verify prompt output" in pack_res, pack_res

            dec_res = by_id[11]["result"]["contents"][0]["text"]
            assert "Idempotency" in dec_res and "idempotency key" in dec_res, dec_res
            assert not _CJK_RE.search(dec_res), dec_res

            assert by_id[12]["error"]["code"] == -32602, by_id[12]
            assert by_id[13]["error"]["code"] == -32002, by_id[13]

            # Chinese language mode check
            zh_env = dict(env, WORKSPACE_MEMORY_LANG="zh")
            zh_res = {r["id"]: r for r in run_stdio(repo, zh_env, [reqs[0], reqs[3], reqs[4], reqs[5]])}
            assert "续接" in zh_res[3]["result"]["messages"][0]["content"]["text"]
            assert "检查点" in zh_res[4]["result"]["messages"][0]["content"]["text"]
            assert "决策" in zh_res[5]["result"]["messages"][0]["content"]["text"]

            # HTTP check
            port = free_port()
            srv = subprocess.Popen(
                [PY, "-B", str(SRC / "server.py"), "--http", f"127.0.0.1:{port}"],
                cwd=repo,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                ready = False
                for _ in range(50):
                    try:
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                        c.request("GET", "/healthz")
                        r = c.getresponse()
                        r.read()
                        c.close()
                        if r.status == 200:
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.1)
                assert ready, "HTTP server did not become ready"

                def post_rpc(body: dict) -> dict:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    c.request("POST", "/mcp", json.dumps(body), {"Content-Type": "application/json"})
                    r = c.getresponse()
                    raw = r.read().decode("utf-8")
                    c.close()
                    assert r.status == 200, (r.status, raw)
                    return json.loads(raw)

                p_list = post_rpc({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
                assert len(p_list["result"]["prompts"]) == 3
                p_get = post_rpc({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "prompts/get",
                    "params": {"name": "resume", "arguments": {"project": "demo-app"}},
                })
                assert "Ship v1.4" in p_get["result"]["messages"][0]["content"]["text"]
                r_tpl = post_rpc({"jsonrpc": "2.0", "id": 3, "method": "resources/templates/list"})
                assert len(r_tpl["result"]["resourceTemplates"]) == 3
                r_read = post_rpc({
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "resources/read",
                    "params": {"uri": "workspace-memory://projects/demo-app/decisions"},
                })
                assert "Idempotency" in r_read["result"]["contents"][0]["text"]
            finally:
                srv.terminate()
                srv.wait(timeout=8)

    check("stdio (en/zh) and HTTP prompts/resources lifecycle", t_prompts_and_resources)

    print("\n== 2. Gemini CLI & OpenCode setup / doctor / uninstall ==")

    def t_gemini_opencode() -> None:
        with tempfile.TemporaryDirectory(prefix="wm-eco-clients-") as tmp:
            base = Path(tmp).resolve()
            repo = base / "projects" / "app"
            repo.mkdir(parents=True)
            (base / "home").mkdir()
            env = clean_env(
                HOME=str(base / "home"),
                USERPROFILE=str(base / "home"),
                CODEX_HOME=str(base / "home/.codex"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(repo.parent),
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_DB=str(base / "data/memory.db"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
                WORKSPACE_MEMORY_EMBED="off",
                WORKSPACE_MEMORY_STARTUP_ARCHIVE="0",
            )
            # Clean repo auto-setup should not create gemini/opencode files
            run_cli(repo, env, "setup", "gemini", "--dry-run")
            assert not (repo / ".gemini/settings.json").exists()
            run_cli(repo, env, "setup", "opencode", "--dry-run")
            assert not (repo / "opencode.json").exists()

            # Preserve unrelated keys in both configs
            (repo / ".gemini").mkdir()
            (repo / ".gemini/settings.json").write_text(
                json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "echo"}}}),
                encoding="utf-8",
            )
            (repo / "opencode.json").write_text(
                json.dumps({"model": "example/model", "mcp": {"servers": {"other": {"type": "local", "command": ["echo"]}}}}),
                encoding="utf-8",
            )

            run_cli(repo, env, "setup", "gemini")
            assert "No changes." in run_cli(repo, env, "setup", "gemini")
            gem = json.loads((repo / ".gemini/settings.json").read_text(encoding="utf-8"))
            assert gem["theme"] == "dark" and "other" in gem["mcpServers"]
            assert gem["mcpServers"]["workspace-memory"] == {"command": "uvx", "args": ["workspace-memory"]}

            run_cli(repo, env, "setup", "opencode")
            assert "No changes." in run_cli(repo, env, "setup", "opencode")
            oc = json.loads((repo / "opencode.json").read_text(encoding="utf-8"))
            assert oc["$schema"] == "https://opencode.ai/config.json"
            assert oc["model"] == "example/model" and "other" in oc["mcp"]["servers"]
            assert oc["mcp"]["servers"]["workspace-memory"] == {
                "type": "local",
                "command": ["uvx", "workspace-memory"],
            }

            doc = run_cli(repo, env, "doctor", "--plain")
            assert "gemini (" in doc and "project config: mcp" in doc, doc
            assert "opencode (" in doc, doc

            # Refuse overwrite/uninstall on modified entry
            gem_mod = dict(gem)
            gem_mod["mcpServers"] = dict(gem["mcpServers"])
            gem_mod["mcpServers"]["workspace-memory"] = {"command": "custom", "args": []}
            (repo / ".gemini/settings.json").write_text(json.dumps(gem_mod), encoding="utf-8")
            run_cli(repo, env, "uninstall", "gemini", fail=True)
            (repo / ".gemini/settings.json").write_text(json.dumps(gem), encoding="utf-8")

            oc_mod = json.loads(json.dumps(oc))
            oc_mod["mcp"]["servers"]["workspace-memory"] = {"type": "local", "command": ["custom"]}
            (repo / "opencode.json").write_text(json.dumps(oc_mod), encoding="utf-8")
            run_cli(repo, env, "uninstall", "opencode", fail=True)
            (repo / "opencode.json").write_text(json.dumps(oc), encoding="utf-8")

            # Clean uninstall preserves unrelated keys
            run_cli(repo, env, "uninstall", "gemini")
            gem_after = json.loads((repo / ".gemini/settings.json").read_text(encoding="utf-8"))
            assert gem_after == {"theme": "dark", "mcpServers": {"other": {"command": "echo"}}}

            run_cli(repo, env, "uninstall", "opencode")
            oc_after = json.loads((repo / "opencode.json").read_text(encoding="utf-8"))
            assert "workspace-memory" not in oc_after["mcp"]["servers"]
            assert oc_after["model"] == "example/model" and "other" in oc_after["mcp"]["servers"]

            # Fresh creation + uninstall deletes created files cleanly
            fresh = base / "projects" / "fresh"
            fresh.mkdir(parents=True)
            run_cli(fresh, env, "setup", "gemini")
            run_cli(fresh, env, "setup", "opencode")
            assert (fresh / ".gemini/settings.json").is_file() and (fresh / "opencode.json").is_file()
            run_cli(fresh, env, "uninstall", "gemini")
            run_cli(fresh, env, "uninstall", "opencode")
            assert not (fresh / ".gemini/settings.json").exists()
            assert not (fresh / "opencode.json").exists()

            # Deprecated opencode mcp.workspace-memory refused on setup
            dep = base / "projects" / "deprecated"
            dep.mkdir(parents=True)
            (dep / "opencode.json").write_text(
                json.dumps({"mcp": {"workspace-memory": {"type": "local", "command": ["uvx", "workspace-memory"]}}}),
                encoding="utf-8",
            )
            run_cli(dep, env, "setup", "opencode", fail=True)
            dep_doc = run_cli(dep, env, "doctor", "--plain")
            assert "opencode (" in dep_doc and "project config: mcp" in dep_doc, dep_doc

            # Auto-detection respects directory/file presence conservatively
            bare = base / "projects" / "bare"
            bare.mkdir(parents=True)
            assert not (bare / ".gemini").exists() and not (bare / "opencode.json").exists()
            (bare / ".gemini").mkdir()
            (bare / ".opencode").mkdir()
            auto_out = subprocess.run(
                [
                    PY,
                    "-B",
                    "-c",
                    "import json, pathlib, wm_clients; print(json.dumps(wm_clients.setup(pathlib.Path.cwd(), 'auto', dry=True)))",
                ],
                cwd=bare,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                check=True,
            ).stdout
            auto_changes = json.loads(auto_out)
            assert any(".gemini" in c for c in auto_changes), auto_changes
            assert "opencode.json" in auto_changes, auto_changes

    check("gemini and opencode setup/doctor/uninstall/conflict/auto", t_gemini_opencode)

    print("\n== 3. Skill, manifests, one-click install links & templates ==")

    def t_manifests_and_links() -> None:
        skill = ROOT / "skills/workspace-memory-handoff/SKILL.md"
        assert skill.is_file() and (ROOT / "docs/SKILL.md").is_file()
        fm = parse_frontmatter(skill)
        assert fm.get("name") == "workspace-memory-handoff", fm
        desc = fm.get("description", "")
        assert 0 < len(desc) <= 1024, len(desc)
        assert fm.get("license") and fm.get("compatibility"), fm

        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m_ver = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
        assert m_ver, "version missing in pyproject.toml"
        ver = m_ver.group(1)

        server_json = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        assert server_json["version"] == ver and server_json["packages"][0]["version"] == ver
        glama_json = json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
        assert glama_json.get("maintainers"), glama_json

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        assert "<!-- mcp-name: io.github.Fqh22/workspace-memory -->" in readme

        # Validate VS Code one-click install URL payload
        m_vscode = re.search(r"https://vscode\.dev/redirect\?url=([^\s)]+)", readme)
        assert m_vscode, "VS Code install badge missing from README.md"
        inner_vscode = urllib.parse.unquote(m_vscode.group(1))
        assert inner_vscode.startswith("vscode:mcp/install?"), inner_vscode
        vscode_payload = json.loads(urllib.parse.unquote(inner_vscode.split("?", 1)[1]))
        assert vscode_payload == {
            "name": "workspace-memory",
            "type": "stdio",
            "command": "uvx",
            "args": ["workspace-memory"],
        }, vscode_payload

        # Validate Cursor one-click install URL payload
        m_cursor = re.search(r"https://cursor\.com/en/install-mcp\?([^\s)]+)", readme)
        assert m_cursor, "Cursor install badge missing from README.md"
        qs = urllib.parse.parse_qs(m_cursor.group(1))
        assert qs.get("name") == ["workspace-memory"], qs
        cursor_payload = json.loads(base64.b64decode(qs["config"][0]).decode("utf-8"))
        assert cursor_payload == {
            "command": "uvx",
            "args": ["workspace-memory"],
        }, cursor_payload

        # Community templates & Dependabot
        for rel in (
            ".github/ISSUE_TEMPLATE/bug_report.yml",
            ".github/ISSUE_TEMPLATE/client_report.yml",
            ".github/ISSUE_TEMPLATE/feature_request.yml",
            ".github/ISSUE_TEMPLATE/config.yml",
            ".github/PULL_REQUEST_TEMPLATE.md",
            ".github/dependabot.yml",
        ):
            p = ROOT / rel
            assert p.is_file() and p.read_text(encoding="utf-8").strip(), rel

        # Ensure docs/install.md & docs/en/install.md still have exactly 3 ```json blocks
        for doc_rel in ("docs/install.md", "docs/en/install.md"):
            blocks = re.findall(r"```json\n(.*?)\n```", (ROOT / doc_rel).read_text(encoding="utf-8"), re.S)
            assert len(blocks) == 3, (doc_rel, len(blocks))

    check("SKILL.md, server.json, glama.json, install badges, and community templates", t_manifests_and_links)

    print("\n== 4. Final en defaults (embed, cleanup, pages, store titles) & retrieval comparison docs ==")

    def t_en_defaults_and_retrieval_docs() -> None:
        # embed.py errors respect WORKSPACE_MEMORY_LANG (en default vs zh)
        def probe_py(code: str, **extra: str) -> str:
            env = clean_env(**extra)
            r = subprocess.run(
                [PY, "-B", "-c", code],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                check=True,
            )
            return r.stdout.strip()

        en_bad = probe_py("import embed; print(embed.error() or '')", WORKSPACE_MEMORY_EMBED="zhipu")
        assert en_bad and "openai" in en_bad.lower() and not _CJK_RE.search(en_bad), en_bad
        zh_bad = probe_py(
            "import embed; print(embed.error() or '')",
            WORKSPACE_MEMORY_EMBED="zhipu",
            WORKSPACE_MEMORY_LANG="zh",
        )
        assert "不支持" in zh_bad, zh_bad

        en_nokey = probe_py(
            "import embed; print(embed.get_key() or ''); print(embed.error() or '')",
            WORKSPACE_MEMORY_EMBED="openai",
            WORKSPACE_MEMORY_EMBED_BASE_URL="https://example.invalid/v1",
        )
        assert "key" in en_nokey.lower() and not _CJK_RE.search(en_nokey), en_nokey

        # cleanup.format_plan() and pages.render_index() respect en default vs zh
        sample_plan = {
            "stats": {"count": 1, "chars": 2048, "byReason": {"session-old": 1}},
            "candidates": [
                {
                    "id": 7,
                    "project": "shop",
                    "kind": "session",
                    "title": "Old session",
                    "chars": 2048,
                    "ageDays": 120.0,
                    "useCount": 0,
                    "reason": "session-old",
                }
            ],
            "neverUsedOld": {"count": 1, "chars": 512, "note": "Notice note"},
            "stalePaths": {"count": 1, "items": [], "note": "Pass --stale-paths"},
        }
        en_plan = probe_py(
            f"import cleanup; print(cleanup.format_plan({sample_plan!r}))",
        )
        assert "Cleanup plan:" in en_plan and not _CJK_RE.search(en_plan), en_plan
        zh_plan = probe_py(
            f"import cleanup; print(cleanup.format_plan({sample_plan!r}))",
            WORKSPACE_MEMORY_LANG="zh",
        )
        assert "清理计划：" in zh_plan, zh_plan

        en_pages = probe_py(
            "import pages; print(pages.render_index([{'title': 'Guide', 'stale': True, 'summary': 'Body'}]))"
        )
        assert "(may be stale)" in en_pages and not _CJK_RE.search(en_pages), en_pages
        zh_pages = probe_py(
            "import pages; print(pages.render_index([{'title': 'Guide', 'stale': True, 'summary': 'Body'}]))",
            WORKSPACE_MEMORY_LANG="zh",
        )
        assert "（可能过时）" in zh_pages, zh_pages

        # store_handoff internal record titles respect en default vs zh
        with tempfile.TemporaryDirectory(prefix="wm-eco-titles-") as tmp:
            base = Path(tmp).resolve()
            env_base = dict(
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(base / "projects"),
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
                WORKSPACE_MEMORY_EMBED="off",
                WORKSPACE_MEMORY_STARTUP_ARCHIVE="0",
            )
            (base / "projects").mkdir()
            title_script = (
                "import json, sys\n"
                "from contextlib import closing\n"
                "from pathlib import Path\n"
                "from store import Store\n"
                "s = Store(Path(sys.argv[1]))\n"
                "with closing(s._conn):\n"
                "    s.checkpoint_put('shop', {'goal': 'Ship'})\n"
                "    s.checkpoint_draft('shop', {'goal': 'Draft'})\n"
                "    rows = {r['kind'] + ':' + r['status']: r['title']\n"
                "            for r in s._conn.execute('SELECT kind, status, title FROM memories')}\n"
                "    print(json.dumps(rows, ensure_ascii=False))\n"
            )
            en_titles = json.loads(
                subprocess.run(
                    [PY, "-B", "-c", title_script, str(base / "en.db")],
                    cwd=ROOT,
                    env=clean_env(**env_base),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                    check=True,
                ).stdout
            )
            assert en_titles.get("handoff:active") == "Project Handoff", en_titles
            assert en_titles.get("checkpoint:active") == "Project Checkpoint", en_titles
            assert en_titles.get("checkpoint:draft") == "Project Checkpoint Draft", en_titles

            zh_titles = json.loads(
                subprocess.run(
                    [PY, "-B", "-c", title_script, str(base / "zh.db")],
                    cwd=ROOT,
                    env=clean_env(**{**env_base, "WORKSPACE_MEMORY_HANDOFFS_ROOT": str(base / "cards-zh")}, WORKSPACE_MEMORY_LANG="zh"),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                    check=True,
                ).stdout
            )
            assert zh_titles.get("handoff:active") == "项目交接卡", zh_titles
            assert zh_titles.get("checkpoint:active") == "项目状态", zh_titles
            assert zh_titles.get("checkpoint:draft") == "项目状态草稿", zh_titles

        # Keyword+Path vs Hybrid Vector retrieval comparison docs & anchor consistency
        for doc_rel, heading in (
            ("docs/en/design.md", "## Retrieval Modes: Keyword vs. Vector"),
            ("docs/design.md", "## 检索模式对比：纯关键词与混合向量"),
        ):
            content = (ROOT / doc_rel).read_text(encoding="utf-8")
            assert heading in content, (doc_rel, heading)
            assert "RRF" in content and "EMBED=off" in content and "EMBED=openai" in content, doc_rel
            assert "k=60" in content and "scripts/reembed.py" in content, doc_rel

        for rel, anchor in (
            ("README.md", "docs/en/design.md#retrieval-modes-keyword-vs-vector"),
            ("docs/en/tools.md", "design.md#retrieval-modes-keyword-vs-vector"),
            ("README_ZH.md", "docs/design.md#检索模式对比纯关键词与混合向量"),
            ("docs/tools.md", "design.md#检索模式对比纯关键词与混合向量"),
        ):
            assert anchor in (ROOT / rel).read_text(encoding="utf-8"), (rel, anchor)

        assert "| Verification |" in (ROOT / "docs/en/clients.md").read_text(encoding="utf-8")
        assert "| 验证状态 |" in (ROOT / "docs/clients.md").read_text(encoding="utf-8")
        assert "1 matching decision(s)" in (ROOT / "README.md").read_text(encoding="utf-8")
        assert "1 matching decision(s)" in (ROOT / "README_ZH.md").read_text(encoding="utf-8")

    check("en defaults for embed/cleanup/pages/titles and keyword vs vector docs", t_en_defaults_and_retrieval_docs)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 失败'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
