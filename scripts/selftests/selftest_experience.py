"""Offline regression checks for cross-client handoff, scoping, routing and CLI UX.

Uses isolated temporary HOME, Git repositories and SQLite stores only.
Never touches real user configs, real databases or external networks.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from mcp_schemas import SERVER_VERSION  # noqa: E402


class Harness:
    def __init__(self, base: Path, name: str):
        self.root = base / name
        self.home = self.root / "home"
        self.work = self.root / "repos" / "shop"
        for d in (
            self.home,
            self.work,
            self.root / "tmp",
            self.root / "data",
            self.home / "local",
            self.home / "roaming",
        ):
            d.mkdir(parents=True, exist_ok=True)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "PATHEXT",
                "SYSTEMROOT",
                "SYSTEMDRIVE",
                "WINDIR",
                "OS",
                "COMSPEC",
                "PROGRAMFILES",
                "LANG",
                "LC_ALL",
            }
        }
        self.env.update(
            {
                k: str(v)
                for k, v in {
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUTF8": "1",
                    "DSH_RAG_EMBED": "off",
                    "DSH_RAG_STARTUP_ARCHIVE": "0",
                    "DSH_RAG_DOCTOR_DSH": "0",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CEILING_DIRECTORIES": str(base),
                    "HOME": self.home,
                    "USERPROFILE": self.home,
                    "APPDATA": self.home / "roaming",
                    "LOCALAPPDATA": self.home / "local",
                    "CODEX_HOME": self.home / ".codex",
                    "TMP": self.root / "tmp",
                    "TEMP": self.root / "tmp",
                    "TMPDIR": self.root / "tmp",
                    "DSH_RAG_PROJECTS_ROOT": self.work.parent,
                    "DSH_RAG_DATA": self.root / "data",
                    "DSH_RAG_DB": self.root / "data" / "memory.db",
                    "DSH_RAG_HANDOFFS_ROOT": self.root / "handoffs",
                    "DSH_RAG_LOG_DIR": self.root / "logs",
                }.items()
            }
        )
        self.run(["git", "init", "-q"])
        (self.work / "README.md").write_text("# Sample shop\n", encoding="utf-8")
        self.run(["git", "add", "README.md"])
        self.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "first",
            ]
        )

    def run(
        self,
        args: list[str],
        data: str = "",
        *,
        accept_fail: bool = False,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            args,
            cwd=cwd or self.work,
            env=self.env,
            input=data.encode("utf-8"),
            capture_output=True,
            timeout=25,
        )
        if result.returncode and not accept_fail:
            raise AssertionError(
                f"Command failed ({result.returncode}): {args}\n"
                f"stdout={result.stdout.decode('utf-8', 'replace')}\n"
                f"stderr={result.stderr.decode('utf-8', 'replace')}"
            )
        return result

    def cli(
        self,
        *args: str,
        event: dict | None = None,
        accept_fail: bool = False,
        cwd: Path | None = None,
    ) -> str:
        res = self.run(
            [sys.executable, "-B", str(SRC / "cli.py"), *args],
            json.dumps(event) if event is not None else "",
            accept_fail=accept_fail,
            cwd=cwd,
        )
        return res.stdout.decode("utf-8").strip()

    def mcp(self, *actions: tuple[str, dict], cwd: Path | None = None) -> list[dict]:
        req: list[dict] = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-experience", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        for idx, (tool, kw) in enumerate(actions, 2):
            req.append(
                {
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": kw},
                }
            )
        res = self.run(
            [sys.executable, "-B", str(SRC / "server.py")],
            "\n".join(json.dumps(r) for r in req) + "\n",
            cwd=cwd,
        )
        replies = {
            r["id"]: r
            for r in (json.loads(line) for line in res.stdout.decode("utf-8").splitlines() if line.strip())
            if "id" in r
        }
        return [replies[i]["result"] for i in range(2, len(actions) + 2)]

    def keep(self, label: str, path: str, project: str = "shop") -> None:
        out = json.loads(
            self.cli(
                "remember",
                "--project",
                project,
                "--kind",
                "decision",
                "--title",
                label,
                "--content",
                f"Rule {label}",
                "--path",
                path,
            )
        )
        assert out.get("ok"), out

    def codex(self, path: str, session: str = "s1") -> str:
        patch = f"*** Begin Patch\n*** Update File: {path}\n@@\n-before\n+after\n*** End Patch"
        return self.cli(
            "codex-hook",
            event={
                "cwd": str(self.work),
                "session_id": session,
                "hook_event_name": "PreToolUse",
                "tool_name": "apply_patch",
                "tool_input": {"command": patch},
            },
        )

    def ag(self, action: str, path: str = "a.py", sid: str = "ag1") -> str:
        return self.cli(
            "antigravity-hook",
            event={
                "cwd": str(self.work),
                "workspacePaths": [str(self.work)],
                "conversationId": sid,
                "hookEventName": action,
                "toolCall": {"name": "edit_file", "args": {"Path": str(self.work / path)}},
            },
        )


def test_control(base: Path) -> None:
    h = Harness(base, "control")
    manual = h.work / "HANDOFF.md"
    manual.write_bytes(b"# Check retry timeout")
    h.cli("setup", "both", "--dry-run")
    assert not (h.work / ".codex").exists()
    assert not (h.work / ".mcp.json").exists()
    assert not Path(h.env["DSH_RAG_DB"]).exists()
    h.cli("setup", "both")
    h.cli("init")
    h.keep("SINGLE", "src/pay.py")
    assert "SINGLE" in h.codex("src/pay.py")
    assert json.loads(h.codex("src/pay.py")) == {}
    h.cli("uninstall")
    assert manual.read_bytes() == b"# Check retry timeout"


def test_mcp_and_cli_scope(base: Path) -> None:
    h = Harness(base, "scope")
    (h.work.parent / "buddy").mkdir()
    h.keep("HERE", "src/pay.py", project="shop")
    h.keep("ELSEWHERE", "src/pay.py", project="buddy")

    args = {"query": "", "path": "src/pay.py"}
    explicit, implicit, cross, conflict = h.mcp(
        ("recall", {**args, "project": "shop"}),
        ("recall", args),
        ("recall", {**args, "all_projects": True}),
        ("recall", {**args, "project": "shop", "all_projects": True}),
    )
    assert "HERE" in str(explicit) and "ELSEWHERE" not in str(explicit)
    assert not implicit.get("isError")
    assert "HERE" in str(implicit) and "ELSEWHERE" not in str(implicit)
    assert "HERE" in str(cross) and "ELSEWHERE" in str(cross)
    assert conflict.get("isError")

    cli_scoped = json.loads(h.cli("recall", "--path", "src/pay.py"))
    titles_scoped = {item["title"] for item in cli_scoped["items"]}
    assert titles_scoped == {"HERE"}, titles_scoped

    cli_all = json.loads(h.cli("recall", "--path", "src/pay.py", "--all-projects"))
    titles_all = {item["title"] for item in cli_all["items"]}
    assert {"HERE", "ELSEWHERE"} <= titles_all, titles_all


def test_path_specificity(base: Path) -> None:
    h = Harness(base, "specificity")
    for i in range(3):
        h.keep(f"GROUP{i}", "app/")
    h.keep("PRECISE", "app/main.py")
    out = h.codex("app/main.py")
    assert "PRECISE" in out, out
    h.keep("ALSO_PRECISE", "app/pay.py")
    multi = h.cli("codex-hook", event={
        "cwd": str(h.work), "session_id": "batch", "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch", "tool_input": {
            "command": "*** Begin Patch\n*** Update File: app/main.py\n*** Add File: app/pay.py\n*** End Patch"
        },
    })
    assert "Rule PRECISE" in multi and "Rule ALSO_PRECISE" in multi and multi.count("Rule ") == 3, multi
    h.keep("ONE_LEVEL", "src/pay*.py")
    h.keep("RECURSIVE", "src/**/*.py")
    deep, shallow = h.mcp(
        ("recall", {"path": "src/payroll/book.py"}),
        ("recall", {"path": "src/Pay.py"}),
    )
    assert "RECURSIVE" in str(deep) and "ONE_LEVEL" not in str(deep)
    assert "RECURSIVE" in str(shallow) and "ONE_LEVEL" in str(shallow)


def test_explicit_path_replacement(base: Path) -> None:
    h = Harness(base, "rebind")
    h.keep("PAY", "old.py")
    args = dict(project="shop", kind="decision", title="PAY", content="Rule PAY", paths=["new.py"])
    skipped, old, wrong, replaced, new, gone = h.mcp(
        ("remember", args),
        ("recall", {"path": "old.py"}),
        ("remember", dict(args, kind="fact", replace_paths=True)),
        ("remember", dict(args, replace_paths=True)),
        ("recall", {"path": "new.py"}),
        ("recall", {"path": "old.py"}),
    )
    assert "replace_paths" in str(skipped) and "Rule PAY" in str(old)
    assert wrong.get("isError") and not replaced.get("isError")
    assert "Rule PAY" in str(new) and "Rule PAY" not in str(gone)
    argv = ["remember", "--project", "shop", "--kind", "decision", "--title", "PAY",
            "--content", "Rule PAY", "--path", "latest.py"]
    dup = json.loads(h.cli(*argv))
    assert dup["paths"] == ["new.py"] and "--replace-paths" in dup["warning"]
    updated = json.loads(h.cli(*argv, "--replace-paths"))
    assert updated["paths_replaced"] and updated["id"] == dup["id"]
    assert updated["paths"] == ["latest.py"] and "Rule PAY" in h.codex("latest.py")


def test_recent_handoff_outcomes(base: Path) -> None:
    h = Harness(base, "outcomes")
    intro = h.cli("init", "--goal", "Initial goal")
    assert "Recent Commits" in intro and "### Done" not in intro
    state = json.loads(h.cli("status", "--stats"))
    assert not any(state["mcp_7d"].values())
    args = {"worktree": str(h.work), "expected_revision": state["revision"]}
    first, merged, rejected = h.mcp(
        ("checkpoint_put", dict(args, goal="New goal")),
        ("checkpoint_put", dict(args, validation=["Retry passed"])),
        ("checkpoint_put", dict(args, goal="Stale overwrite")),
    )
    assert not first.get("isError"), first
    assert merged["structuredContent"]["auto_merged"], merged
    assert rejected["structuredContent"]["publication"]["status"] == "conflict", rejected
    assert json.loads(h.cli("status", "--stats"))["mcp_7d"] == {
        "synced": 2, "merged": 1, "conflicts": 1, "manual": 0, "failed": 0,
    }
    view = h.cli("resume")
    assert "New goal" in view and "Retry passed" in view
    assert "Recent Commits" not in view and "Stale overwrite" not in view


def test_freshness_consistency_unicode_and_sampling(base: Path) -> None:
    # 1. Same revision agreement between MCP and CLI with a.py + z.py
    h1 = Harness(base, "fresh-same")
    for name in ("a.py", "z.py"):
        (h1.work / name).write_text("a", encoding="utf-8")
    p = {"project": "shop", "worktree": str(h1.work)}
    saved, read = h1.mcp(
        ("checkpoint_put", {**p, "goal": "Pay once", "files": [{"path": "z.py", "why": "target"}]}),
        ("handoff_pack", p),
    )
    assert saved.get("structuredContent", {}).get("publication", {}).get("status") == "synced"
    assert "🟢" in str(read) and "🟢" in h1.cli("resume")

    # 2. Non-ASCII filename (git path quoting / escaping)
    h2 = Harness(base, "fresh-unicode")
    (h2.work / "支付.py").write_text("v1", encoding="utf-8")
    p2 = {"project": "shop", "worktree": str(h2.work)}
    saved2, _ = h2.mcp(
        ("checkpoint_put", {**p2, "goal": "Pay once", "files": [{"path": "支付.py", "why": "target"}]}),
        ("handoff_pack", p2),
    )
    assert saved2.get("structuredContent", {}).get("publication", {}).get("status") == "synced"
    (h2.work / "支付.py").write_text("v2", encoding="utf-8")
    resume_u = h2.cli("resume")
    assert "🟢" not in resume_u and "Pay once" in resume_u
    assert "支付.py" in resume_u

    # 3. 26 untracked files stay fresh via stat signatures; edits are caught; > MAX_STAT_FILES falls back to unknown
    h3 = Harness(base, "fresh-sampling")
    for i in range(26):
        (h3.work / f"f{i:02d}.py").write_text("a", encoding="utf-8")
    p3 = {"project": "shop", "worktree": str(h3.work)}
    saved3, read3 = h3.mcp(
        ("checkpoint_put", {**p3, "goal": "Pay once"}),
        ("handoff_pack", p3),
    )
    assert saved3.get("structuredContent", {}).get("publication", {}).get("status") == "synced"
    assert "🟢" in str(read3)
    (h3.work / "f25.py").write_text("updated", encoding="utf-8")
    resume_s = h3.cli("resume")
    assert "🟢" not in resume_s and "Pay once" in resume_s

    h4 = Harness(base, "fresh-overflow")
    for i in range(501):
        (h4.work / f"g{i:03d}.py").write_text("a", encoding="utf-8")
    p4 = {"project": "shop", "worktree": str(h4.work)}
    saved4, read4 = h4.mcp(
        ("checkpoint_put", {**p4, "goal": "Pay once"}),
        ("handoff_pack", p4),
    )
    assert saved4.get("structuredContent", {}).get("publication", {}).get("status") == "synced"
    assert "🟢" not in str(read4)


def test_antigravity_duplicate_and_conflict(base: Path) -> None:
    # A. Identical duplicate managed stdio -> still works, doctor warns, setup consolidates
    h1 = Harness(base, "ag-dup")
    h1.cli("setup", "antigravity")
    h1.cli("init")
    gcfg = h1.home / ".gemini" / "config" / "mcp_config.json"
    gcfg.parent.mkdir(parents=True, exist_ok=True)
    gcfg.write_text(
        json.dumps({"mcpServers": {"workspace-memory": {"command": "uvx", "args": ["--offline", "workspace-memory"]}}}),
        encoding="utf-8",
    )
    assert "Sample shop" in h1.ag("SessionStart")
    doc_dup = h1.cli("doctor", "--plain", accept_fail=True).lower()
    assert "duplicate" in doc_dup, doc_dup
    h1.cli("setup", "antigravity")
    assert not (h1.work / ".agents" / "mcp_config.json").exists()
    assert "Sample shop" in h1.ag("SessionStart", sid="ag2")

    # B. Conflicting project vs global registration -> doctor names conflict, hook fails open
    h2 = Harness(base, "ag-conflict")
    h2.cli("setup", "antigravity")
    h2.cli("init")
    gcfg2 = h2.home / ".gemini" / "config" / "mcp_config.json"
    gcfg2.parent.mkdir(parents=True, exist_ok=True)
    gcfg2.write_text(
        json.dumps({"mcpServers": {"workspace-memory": {"serverUrl": "http://127.0.0.1:8765/mcp"}}}),
        encoding="utf-8",
    )
    assert json.loads(h2.ag("SessionStart")) == {}
    doc_conf = h2.cli("doctor", "--plain", accept_fail=True).lower()
    assert "conflicting antigravity" in doc_conf, doc_conf


def test_antigravity_batched_queue(base: Path) -> None:
    h = Harness(base, "ag-queue")
    h.cli("setup", "antigravity")
    for n in range(4):
        h.keep(f"PENDING{n}", "a.py" if n < 3 else "b.py")
    h.ag("PreToolUse", "a.py")
    h.ag("PreToolUse", "b.py")
    turn1 = h.ag("PreInvocation")
    turn2 = h.ag("PreInvocation")
    turn3 = h.ag("PreInvocation")
    assert all(f"PENDING{n}" in turn1 for n in range(3)), turn1
    assert "PENDING3" not in turn1
    assert "PENDING3" in turn2, turn2
    assert json.loads(turn3) == {}, turn3


def test_disabled_codex_never_falls_back(base: Path) -> None:
    h = Harness(base, "codex-disabled")
    cfg = h.home / ".codex" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    item = '[mcp_servers.workspace-memory]\nurl = "http://127.0.0.1:1/mcp"\n'
    cfg.write_text(item, encoding="utf-8")
    h.cli("setup", "codex")
    h.keep("ONLY_LOCAL", "pay.py")
    cfg.write_text(item + "enabled = false\n", encoding="utf-8")
    assert "ONLY_LOCAL" not in h.codex("pay.py")
    assert json.loads(h.codex("pay.py")) == {}
    doc = h.cli("doctor", "--plain", accept_fail=True).lower()
    assert "disabled" in doc, doc
    (h.work / ".codex/config.toml").write_text(
        '[mcp_servers.workspace-memory]\ncommand = "uvx"\nargs = ["--offline", "workspace-memory"]\n',
        encoding="utf-8",
    )
    assert json.loads(h.codex("pay.py", "disabled")) == {}
    cfg.write_text(item, encoding="utf-8")
    assert json.loads(h.codex("pay.py", "conflict")) == {}


def test_reject_generic_edit_on_structured_records(base: Path) -> None:
    h = Harness(base, "reject-edit")
    h.cli("init", "--goal", "Keep payments idempotent", "--next", "Add timeout retry test")
    before = (h.work / "HANDOFF.md").read_text(encoding="utf-8")
    items = json.loads(h.cli("recent", "--project", "shop"))["items"]
    checked = 0
    for kind in ("handoff", "checkpoint"):
        rec = next((item for item in items if item["kind"] == kind), None)
        if rec is None:
            continue
        checked += 1
        resp = json.loads(
            h.cli("update", "--id", str(rec["id"]), "--content", f"BAD_EDIT_{kind}", accept_fail=True)
        )
        assert resp.get("ok") is False, resp
    assert checked >= 1
    assert (h.work / "HANDOFF.md").read_text(encoding="utf-8") == before


def test_new_cli_entrypoints(base: Path) -> None:
    h = Harness(base, "cli-new")
    ver = h.cli("--version")
    assert f"workspace-memory {SERVER_VERSION}" in ver, ver

    h.cli(
        "init",
        "--goal",
        "Avoid duplicate charges",
        "--next",
        "Add timeout retry test",
        "--question",
        "Who owns timeout threshold?",
    )
    h.keep("IDEMPOTENT", "src/pay*.py")

    short_resume = h.cli("resume")
    assert "Avoid duplicate charges" in short_resume
    assert "Add timeout retry test" in short_resume
    assert "Who owns timeout threshold?" in short_resume

    full_resume = h.cli("resume", "--full")
    assert "expected_revision" in full_resume and len(full_resume) > len(short_resume)

    path_preview = h.cli("resume", "--path", "src/pay.py")
    assert "IDEMPOTENT" in path_preview
    # Read-only preview must not mark the decision as seen for real hooks
    h.cli("setup", "codex")
    assert "IDEMPOTENT" in h.codex("src/pay.py")

    stats = h.cli("status", "--stats", "--plain")
    assert "codex" in stats.lower() or "fresh" in stats.lower() or "🟢" in stats

    demo_out = h.cli("demo")
    assert "simulated" in demo_out.lower()
    assert "Codex" in demo_out and "Antigravity" in demo_out
    assert "0 extra context bytes" in demo_out


def main() -> int:
    tests = [
        test_control,
        test_mcp_and_cli_scope,
        test_path_specificity,
        test_explicit_path_replacement,
        test_recent_handoff_outcomes,
        test_freshness_consistency_unicode_and_sampling,
        test_antigravity_duplicate_and_conflict,
        test_antigravity_batched_queue,
        test_disabled_codex_never_falls_back,
        test_reject_generic_edit_on_structured_records,
        test_new_cli_entrypoints,
    ]
    with tempfile.TemporaryDirectory(prefix="wm-exp-") as tmp:
        base = Path(tmp).resolve()
        for fn in tests:
            fn(base)
            print(f"OK  {fn.__name__}")
    print(f"selftest_experience: {len(tests)}/{len(tests)} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
