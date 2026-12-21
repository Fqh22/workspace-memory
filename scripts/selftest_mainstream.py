"""Regression suite for mainstream open-source defaults and cross-platform behavior."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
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
    proc = subprocess.run(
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
        assert proc.returncode != 0, f"expected failure for {args}: {proc.stdout}"
        return proc.stderr or proc.stdout
    assert proc.returncode == 0, f"{args} failed: {proc.stderr}\n{proc.stdout}"
    return proc.stdout


def main() -> int:
    failed = 0

    def check(name: str, fn) -> None:
        nonlocal failed
        try:
            fn()
            print("  ✓", name)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {name} -> {type(exc).__name__}: {exc}")

    print("== 1. MCP English schemas, annotations, version and default core profile ==")

    def t_schemas() -> None:
        sys.path.insert(0, str(SRC))
        import mcp_schemas

        read_only = {
            "recall", "pages_search", "pages_index", "handoff_get", "memory_recent",
            "memory_stats", "handoff_pack", "checkpoint_get", "cache_stats", "doctor",
        }
        assert len(mcp_schemas.TOOLS) == 19
        assert not _CJK_RE.search(mcp_schemas.SERVER_INSTRUCTIONS)
        for tool in mcp_schemas.TOOLS:
            name = tool["name"]
            assert not _CJK_RE.search(tool["description"]), f"CJK in description: {name}"
            for pname, pspec in tool["inputSchema"].get("properties", {}).items():
                desc = pspec.get("description", "")
                assert not _CJK_RE.search(desc), f"CJK in {name}.{pname}: {desc}"
            ann = tool.get("annotations")
            assert isinstance(ann, dict), f"missing annotations: {name}"
            assert set(ann) >= {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
            assert ann["readOnlyHint"] is (name in read_only), f"wrong readOnlyHint: {name}"

        pyproj = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'^version\s*=\s*"([^"]+)"', pyproj, re.M)
        assert m and mcp_schemas.SERVER_VERSION == m.group(1), (mcp_schemas.SERVER_VERSION, m)

        # Unset profile must resolve to core for both stdio and http
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKSPACE_MEMORY_TOOL_PROFILE", None)
            os.environ.pop("DSH_RAG_TOOL_PROFILE", None)
            assert mcp_schemas.resolve_tool_profile("stdio") == "core"
            assert mcp_schemas.resolve_tool_profile("http") == "core"
            core = {t["name"] for t in mcp_schemas.visible_tools("core")}
            assert len(core) == 13 and "archive_sessions" not in core and "cache_stats" not in core
            assert len(mcp_schemas.visible_tools("lite")) == 5
            assert len(mcp_schemas.visible_tools("full")) == 19

    check("English schemas, MCP annotations, version match and core default", t_schemas)

    print("\n== 2. Default English HANDOFF, legacy dsh-rag compat, freshness and adaptive tokens ==")

    def t_bilingual_and_tokens() -> None:
        with tempfile.TemporaryDirectory(prefix="wm-main-") as tmp:
            base = Path(tmp).resolve()
            repo = base / "projects" / "app"
            repo.mkdir(parents=True)
            env = clean_env(
                HOME=str(base / "home"),
                USERPROFILE=str(base / "home"),
                CODEX_HOME=str(base / "home/.codex"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(repo.parent),
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_DB=str(base / "mem.db"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
                WORKSPACE_MEMORY_EMBED="off",
                WORKSPACE_MEMORY_DOCTOR_DSH="0",
                WORKSPACE_MEMORY_STARTUP_ARCHIVE="0",
            )
            subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True, env=env)
            (repo / "README.md").write_text("# Sample App\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True, env=env)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
                check=True, env=env,
            )

            # Default init generates English HANDOFF with new markers and --git-exclude works idempotently
            run_cli(repo, env, "init", "--goal", "Ship v1.4", "--next", "Verify annotations", "--git-exclude")
            card_text = (repo / "HANDOFF.md").read_text(encoding="utf-8")
            assert card_text.startswith("<!-- workspace-memory: shared-handoff -->"), card_text[:80]
            assert "Shared Handoff" in card_text and "Updated:" in card_text and "### Goal" in card_text
            assert "dsh-rag" not in card_text
            exclude = repo / ".git/info/exclude"
            assert exclude.read_text(encoding="utf-8").splitlines().count("HANDOFF.md") == 1
            status_out = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain"],
                capture_output=True, text=True, check=True, env=env,
            ).stdout
            assert "HANDOFF.md" not in status_out, status_out
            # Idempotent --git-exclude on existing HANDOFF.md
            run_cli(repo, env, "init", "--git-exclude")
            assert exclude.read_text(encoding="utf-8").splitlines().count("HANDOFF.md") == 1

            # English freshness fresh / stale / claim output
            fresh_out = run_cli(repo, env, "resume")
            assert "Handoff freshness: 🟢 fresh" in fresh_out, fresh_out
            (repo / "README.md").write_text("# Sample App v2\n", encoding="utf-8")
            stale_out = run_cli(repo, env, "resume")
            assert "Handoff freshness: 🔴 stale" in stale_out, stale_out

            # Legacy dsh-rag Chinese card upgrades seamlessly instead of becoming manual
            legacy_repo = base / "projects" / "legacy"
            legacy_repo.mkdir(parents=True)
            legacy_card = (
                "<!-- dsh-rag: shared-handoff -->\n"
                "<!-- dsh-rag: checkpoint -->\n"
                "# legacy · 共享交接\n\n"
                "更新时间：2026-12-01T12:00:00+08:00\n\n"
                "## 基线（稳定）\nLegacy stack\n\n"
                "---\n<!-- dsh-rag: checkpoint card -->\n\n"
                "### 当前目标\nKeep working\n"
            )
            (legacy_repo / "HANDOFF.md").write_text(legacy_card, encoding="utf-8")
            inline = (
                "import hashlib, json\n"
                "from contextlib import closing\n"
                "from pathlib import Path\n"
                "import card, freshness, projects\n"
                "from store import Store\n"
                f"md = Path({str(legacy_repo / 'HANDOFF.md')!r})\n"
                "parts = projects.checkpoint_handoff_parts(md.read_text(encoding='utf-8'))\n"
                "assert parts is not None and 'Legacy stack' in parts[0], parts\n"
                "rev = hashlib.sha256(md.read_bytes()).hexdigest()\n"
                "s = Store()\n"
                "pub = {}\n"
                "with closing(s._conn):\n"
                "    s.checkpoint_put('legacy', {'goal': 'Upgraded'}, expected_revision=rev, publication=pub)\n"
                "en_tok = card.est_tokens('a' * 1200)\n"
                "zh_tok = card.est_tokens('测' * 320)\n"
                "big_en = card.build_pack('legacy', card='word ' * 1200, checkpoint={'baseline': 'Python'}, facts=[], budget_tokens=2000)\n"
                "tail = freshness.format_tail({'state': 'fresh', 'branch': 'main', 'head_short': 'abc1234'}, "
                "[{'actor': 'cursor', 'focus': 'docs', 'files': ['a.py'], 'claim_id': 'c1', 'expires_at': '2099-01-01T00:00:00+00:00'}])\n"
                "print(json.dumps({'pub': pub, 'en_tok': en_tok, 'zh_tok': zh_tok, 'trunc': big_en['truncated'], 'tail': tail}))\n"
            )
            res = subprocess.run([PY, "-c", inline], env=env, capture_output=True, text=True, encoding="utf-8", check=True)
            info = json.loads(res.stdout)
            assert info["pub"]["status"] == "synced", info["pub"]
            upgraded = (legacy_repo / "HANDOFF.md").read_text(encoding="utf-8")
            assert upgraded.startswith("<!-- workspace-memory: shared-handoff -->") and "dsh-rag" not in upgraded
            assert 250 <= info["en_tok"] <= 350, info["en_tok"]
            assert 180 <= info["zh_tok"] <= 220, info["zh_tok"]
            assert info["trunc"] == [], info["trunc"]
            assert any("🟡 Active claim: [cursor] docs" in line for line in info["tail"]), info["tail"]

    check("English HANDOFF, --git-exclude, legacy upgrade, freshness and adaptive tokens", t_bilingual_and_tokens)

    print("\n== 3. Cursor/VS Code setup, no --offline on MCP, legacy compat and worktree anchor ==")

    def t_clients_and_worktree() -> None:
        with tempfile.TemporaryDirectory(prefix="wm-cli-") as tmp:
            base = Path(tmp).resolve()
            main_repo = base / "dir_a" / "repo"
            main_repo.mkdir(parents=True)
            env = clean_env(
                HOME=str(base / "home"),
                USERPROFILE=str(base / "home"),
                CODEX_HOME=str(base / "home/.codex"),
                WORKSPACE_MEMORY_PROJECTS_ROOT=str(main_repo.parent),
                WORKSPACE_MEMORY_DATA=str(base / "data"),
                WORKSPACE_MEMORY_DB=str(base / "mem.db"),
                WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
                WORKSPACE_MEMORY_EMBED="off",
                WORKSPACE_MEMORY_DOCTOR_DSH="0",
                WORKSPACE_MEMORY_STARTUP_ARCHIVE="0",
            )
            subprocess.run(["git", "-C", str(main_repo), "init", "-q", "-b", "main"], check=True, env=env)
            (main_repo / "a.txt").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(main_repo), "add", "a.txt"], check=True, env=env)
            subprocess.run(
                ["git", "-C", str(main_repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
                check=True, env=env,
            )

            # Cursor & VS Code dry-run, setup, idempotence, doctor, uninstall
            assert ".cursor" in run_cli(main_repo, env, "setup", "cursor", "--dry-run")
            assert not (main_repo / ".cursor/mcp.json").exists()
            run_cli(main_repo, env, "setup", "cursor")
            cursor_cfg = json.loads((main_repo / ".cursor/mcp.json").read_text(encoding="utf-8"))
            assert cursor_cfg["mcpServers"]["workspace-memory"] == {"command": "uvx", "args": ["workspace-memory"]}
            assert "No changes" in run_cli(main_repo, env, "setup", "cursor")

            assert ".vscode" in run_cli(main_repo, env, "setup", "vscode", "--dry-run")
            run_cli(main_repo, env, "setup", "vscode")
            vscode_cfg = json.loads((main_repo / ".vscode/mcp.json").read_text(encoding="utf-8"))
            assert vscode_cfg["servers"]["workspace-memory"] == {
                "type": "stdio", "command": "uvx", "args": ["workspace-memory"],
            }
            doc = run_cli(main_repo, env, "doctor", "--plain")
            assert "cursor" in doc.lower() and "vscode" in doc.lower(), doc
            run_cli(main_repo, env, "uninstall", "cursor")
            run_cli(main_repo, env, "uninstall", "vscode")
            assert not (main_repo / ".cursor/mcp.json").exists()
            assert not (main_repo / ".vscode/mcp.json").exists()

            # Default Claude/Antigravity/Codex MCP args omit --offline; hooks keep --offline; legacy recognized
            run_cli(main_repo, env, "setup", "claude")
            run_cli(main_repo, env, "setup", "antigravity")
            mcp = json.loads((main_repo / ".mcp.json").read_text(encoding="utf-8"))
            assert mcp["mcpServers"]["workspace-memory"]["args"] == ["workspace-memory"]
            ag_mcp = json.loads((main_repo / ".agents/mcp_config.json").read_text(encoding="utf-8"))
            assert ag_mcp["mcpServers"]["workspace-memory"]["args"] == ["workspace-memory"]
            claude_hooks = (main_repo / ".claude/settings.local.json").read_text(encoding="utf-8")
            assert "uvx --offline workspace-memory claude-hook" in claude_hooks
            # Replace with legacy --offline args and confirm uninstall still succeeds cleanly
            mcp["mcpServers"]["workspace-memory"]["args"] = ["--offline", "workspace-memory"]
            (main_repo / ".mcp.json").write_text(json.dumps(mcp), encoding="utf-8")
            ag_mcp["mcpServers"]["workspace-memory"]["args"] = ["--offline", "workspace-memory"]
            (main_repo / ".agents/mcp_config.json").write_text(json.dumps(ag_mcp), encoding="utf-8")
            run_cli(main_repo, env, "uninstall", "claude")
            run_cli(main_repo, env, "uninstall", "antigravity")
            assert not (main_repo / ".mcp.json").exists()
            assert not (main_repo / ".agents/mcp_config.json").exists()

            # Linked git worktree under a different parent directory shares default DATA directory
            wt_dir = base / "dir_b" / "repo-wt"
            wt_dir.parent.mkdir(parents=True)
            subprocess.run(["git", "-C", str(main_repo), "worktree", "add", "-q", "-b", "wt", str(wt_dir)], check=True, env=env)
            bare_env = clean_env(HOME=str(base / "home"), USERPROFILE=str(base / "home"))
            probe_code = (
                "import os, sys, workspace_memory as wm; "
                f"os.chdir({str(main_repo)!r}); wm._configure(); d1 = os.environ['WORKSPACE_MEMORY_DATA']; "
                "print(d1)"
            )
            probe_wt = (
                "import os, sys, workspace_memory as wm; "
                f"os.chdir({str(wt_dir)!r}); wm._configure(); d2 = os.environ['WORKSPACE_MEMORY_DATA']; "
                "print(d2)"
            )
            d1 = subprocess.run([PY, "-c", probe_code], env=bare_env, capture_output=True, text=True, check=True).stdout.strip()
            d2 = subprocess.run([PY, "-c", probe_wt], env=bare_env, capture_output=True, text=True, check=True).stdout.strip()
            assert d1 == d2, (d1, d2)

    check("Cursor/VS Code, no --offline MCP args, legacy compat and cross-dir worktree store", t_clients_and_worktree)

    print("\n== 4. Symlink ancestor allowed, inner symlink rejected ==")

    def t_symlinks() -> None:
        sys.path.insert(0, str(SRC))
        import wm_clients

        with tempfile.TemporaryDirectory(prefix="wm-sym-") as tmp:
            base = Path(tmp).resolve()
            real_root = base / "real_mount" / "repo"
            real_root.mkdir(parents=True)
            (real_root / ".mcp.json").write_text("{}", encoding="utf-8")
            outside = base / "outside.json"
            outside.write_text("{}", encoding="utf-8")
            mount_link = base / "linked_mount"
            try:
                mount_link.symlink_to(base / "real_mount", target_is_directory=True)
                inner_link = real_root / "escape.json"
                inner_link.symlink_to(outside)
                # Ancestor symlink must be allowed
                data = wm_clients._read(mount_link / "repo" / ".mcp.json", mount_link / "repo")
                assert data == b"{}"
                # Symlink inside root must be refused
                try:
                    wm_clients._read(inner_link, real_root)
                except ValueError as exc:
                    assert "Refusing redirected config" in str(exc)
                else:
                    raise AssertionError("expected ValueError for inner symlink")
            except OSError:
                # Windows without symlink privilege: verify _check_no_redirect via mock
                fake_base = Path(tmp) / "linked_root"
                fake_cfg = fake_base / ".claude" / "settings.local.json"
                orig_is_sym = Path.is_symlink
                orig_resolve = Path.resolve

                def fake_resolve(self: Path, strict: bool = False) -> Path:
                    s = str(self)
                    if s.startswith(str(fake_base)):
                        return Path(s.replace("linked_root", "real_root", 1))
                    return orig_resolve(self, strict=strict)

                with mock.patch.object(Path, "is_symlink", lambda self: False), \
                     mock.patch.object(Path, "resolve", fake_resolve):
                    wm_clients._check_no_redirect(fake_cfg, fake_base)

                with mock.patch.object(
                    Path, "is_symlink",
                    lambda self: self.name == ".claude" or orig_is_sym(self),
                ):
                    try:
                        wm_clients._check_no_redirect(fake_cfg, fake_base)
                    except ValueError as exc:
                        assert "Refusing redirected config" in str(exc)
                    else:
                        raise AssertionError("expected ValueError for inner .claude symlink")

    check("Ancestor symlink allowed and inner symlink rejected", t_symlinks)

    print(f"\n结果: {'全部通过' if failed == 0 else f'{failed} 失败'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
