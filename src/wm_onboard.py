"""First handoff, resume and project-local client setup. No model calls."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import card
import freshness
import projects
from store import Store

COMMANDS = ("demo", "init", "resume", "setup", "uninstall")
MANIFESTS = {
    "pyproject.toml": "Python",
    "package.json": "Node.js",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "pom.xml": "Java",
    "requirements.txt": "Python",
}


def register(sub):
    sub.add_parser("demo", help="Try handoff and decision recall in a disposable project")
    init = sub.add_parser("init", help="Seed a missing HANDOFF.md from local repository evidence")
    init.add_argument("--dry-run", action="store_true")
    init.add_argument("--goal", help="Current goal, in your own words")
    init.add_argument("--next", help="First action for the next agent")
    init.add_argument("--question", help="An open question to carry into the next session")
    init.add_argument("--git-exclude", action="store_true", help="Add HANDOFF.md to .git/info/exclude so it stays local and untracked")
    resume = sub.add_parser("resume", help="Print the bounded handoff and its freshness")
    resume.add_argument("--budget", type=int, default=1000)
    resume.add_argument("--path", help="Preview up to three matching decisions without marking them seen")
    resume.add_argument("--full", action="store_true", help="Include the raw agent context and revision")
    for cmd in ("setup", "uninstall"):
        parser = sub.add_parser(cmd, help=f"{cmd} project-local MCP and event hooks")
        parser.add_argument(
            "client",
            choices=["auto", "claude", "codex", "antigravity", "cursor", "vscode", "gemini", "opencode", "both"],
            nargs="?",
            default="auto",
        )
        parser.add_argument("--dry-run", action="store_true")


def current():
    cwd = Path.cwd().resolve()
    name = projects.project_from_cwd(str(cwd))
    root = projects.project_dir(name) if name else None
    if root is not None:
        root = root.resolve()
    if not root or not cwd.is_relative_to(root):
        raise ValueError("Unknown project. Run inside a project under WORKSPACE_MEMORY_PROJECTS_ROOT / DSH_RAG_PROJECTS_ROOT.")
    if projects.nested_git_root(cwd, root) is not None:
        raise ValueError("Nested repository. Register it or set WORKSPACE_MEMORY_PROJECTS_ROOT / DSH_RAG_PROJECTS_ROOT to its parent.")
    return name, root


def _excerpt(text):
    # Only short public-looking labels. Never copy arbitrary document bodies or diffs.
    if re.search(r"(?i)password|secret|token|api.?key|private.?key|://|@|[a-z0-9_-]{28,}|密码|密钥", text):
        return ""
    return " ".join(text.split())[:100]


def evidence(root):
    root_res = root.resolve()
    files = []
    for name in ("README.md", "README.rst", "README", "AGENTS.md", "CLAUDE.md", *MANIFESTS):
        path = root / name
        if path.is_symlink() or not path.is_file() or path.resolve().parent != root_res:
            continue
        why = MANIFESTS.get(name)
        if not why:
            with path.open("rb") as stream:
                head = stream.read(8192).decode("utf-8-sig", errors="replace")
            title = next((s.strip("# ") for s in head.splitlines() if s.startswith("# ")), "")
            why = _excerpt(title) or "Project documentation"
        files.append({"path": name, "why": why})
    commits = []
    if (root / ".git").exists():
        try:
            result = subprocess.run(
                ["git", "-C", str(root), "log", "-5", "--no-show-signature", "--format=%h %s"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf8",
                errors="replace",
                timeout=2,
                check=True,
            )
            for line in result.stdout.splitlines():
                sha, _, subject = line.partition(" ")
                if re.fullmatch("[0-9a-f]{4,64}", sha):
                    commits.append(f"Git {sha}  {_excerpt(subject) or '[subject omitted]'}")
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "baseline": "Initial repository inventory. Treat commit subjects as historical context only.",
        "recent_commits": commits,
        "files": files,
        "next": ["Confirm the current goal and remaining work with the maintainer."],
    }


def _ensure_git_exclude(root):
    if not (root / ".git").exists():
        return False
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf8",
            errors="replace",
            timeout=2,
            check=True,
        )
        rel = result.stdout.strip()
        if not rel:
            return False
        exclude = Path(rel) if Path(rel).is_absolute() else (root / rel)
        exclude.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if "HANDOFF.md" in [line.strip() for line in existing.splitlines()]:
            return False
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        exclude.write_text(existing + sep + "HANDOFF.md\n", encoding="utf-8")
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def initialize(name, root, dry, *, goal=None, next_step=None, question=None, git_exclude=False):
    path = root / "HANDOFF.md"
    if path.is_symlink():
        raise ValueError("Refusing a linked HANDOFF.md")
    if path.exists():
        print("Existing HANDOFF.md preserved. Run uvx workspace-memory resume.")
        if git_exclude and not dry and _ensure_git_exclude(root):
            print("Added HANDOFF.md to .git/info/exclude.")
        return
    patch = evidence(root)
    if goal:
        patch["goal"] = goal
    if next_step:
        patch["next"] = [next_step]
    if question:
        patch["open_questions"] = [question]
    print(patch["baseline"], card.render_card(name, patch), sep="\n")
    if dry:
        print("Preview only. No files written.")
        return
    store = Store()
    with closing(store._conn), store.handoff_update(name, projects.MISSING_REVISION):
        if store.normalize_project(name).lower() != name.lower() or path.exists() or path.is_symlink():
            raise ValueError("Project identity or handoff changed. Check workspace-memory doctor --plain.")
        if store.get_checkpoint(name) or store.get_handoff(name) or store.get_draft(name):
            raise ValueError("Existing memory preserved. Review workspace-memory resume and drafts.")
        publication = {}
        store.checkpoint_put(
            name,
            patch,
            source="init",
            expected_revision=projects.MISSING_REVISION,
            publication=publication,
        )
        if publication.get("status") != "synced":
            raise ValueError("Checkpoint stored locally but HANDOFF.md was not published. Run resume.")
        _, rev = store.published_handoff(name)
        cp = store.get_checkpoint(name)
        snap = freshness.capture_snapshot(
            root, actor="init", tracked_files=[f["path"] for f in patch["files"]]
        )
        snap["checkpoint_meta"] = cp.meta
        store.save_snapshot(name, rev, snap)
    if git_exclude and _ensure_git_exclude(root):
        print("Added HANDOFF.md to .git/info/exclude.")
    print("Created HANDOFF.md. Review it before sharing. Run uvx workspace-memory resume.")


def run(args):
    try:
        if args.cmd == "demo":
            return demo()
        name, root = current()
        if args.cmd == "init":
            initialize(
                name,
                root,
                args.dry_run,
                goal=args.goal,
                next_step=args.next,
                question=args.question,
                git_exclude=args.git_exclude,
            )
        elif args.cmd == "resume":
            import wm_hooks

            store = Store()
            with closing(store._conn):
                if store.normalize_project(name).lower() != name.lower():
                    raise ValueError("Project alias mismatch. Check the project registry.")
                budget = max(100, min(10000, args.budget))
                print(wm_hooks.context(store, name, root, budget, human=not args.full)
                      or "No handoff yet. Run uvx workspace-memory init --dry-run.")
                if args.path:
                    print(wm_hooks.preview_path(store, name, root, args.path))
        else:
            import wm_clients

            changes = wm_clients.setup(root, args.client, args.cmd == "uninstall", args.dry_run)
            print(("Preview" if args.dry_run else args.cmd) + f" · {root.name}")
            print("\n".join(changes) or "No changes.")
            if args.cmd == "setup":
                print(
                    "Restart your client and review project trust, MCP and hooks. Run uvx workspace-memory doctor --plain."
                )
        return 0
    except (
        ValueError,
        TypeError,
        OSError,
        sqlite3.Error,
        projects.HandoffConflict,
        subprocess.TimeoutExpired,
    ) as exc:
        print(f"workspace-memory: {exc}", file=sys.stderr)
        return 1


def report(store=None):
    import wm_clients
    import wm_hooks

    try:
        name, root = current()
    except ValueError as exc:
        return {"matched": False, "text": str(exc)}
    config = wm_clients.inspect(root)
    history = wm_hooks.activity(name)
    local_id = store.store_id() if store else None
    warnings = []
    handoff = (root / "HANDOFF.md").is_file() and not (root / "HANDOFF.md").is_symlink()
    lines = [
        f"Project: {name} ({root})",
        "uvx: " + ("available" if config["uvx"] else "missing"),
        "HANDOFF.md: " + ("present" if handoff else "missing. Run workspace-memory init --dry-run."),
    ]
    for client in wm_clients.FILES:
        checks = config[client]
        if client == "antigravity":
            events = (*wm_hooks.EVENTS, "PreInvocation", "Stop")
        elif client in ("cursor", "vscode", "gemini", "opencode"):
            events = ()
        else:
            events = wm_hooks.EVENTS
        installed = [key for key in ("mcp", *events) if checks.get(key)]
        binary = "on PATH" if checks["available"] else "CLI not on PATH"
        lines.append(f"{client} ({binary}) project config: " + (", ".join(installed) or "not detected"))
        if "transport" in checks:
            note = "configuration only"
            scope = checks.get("scope")
            if scope in ("global", "project", "duplicate"):
                note += f", {scope}"
            if scope == "project":
                note += "; verify workspace loading in your client (agy 1.5.25 may omit it from mcp list)"
            if scope == "duplicate":
                warnings.append("Antigravity duplicate stdio entries. Preview setup antigravity --dry-run to consolidate managed entries.")
            if checks["transport"] == "disabled":
                warnings.append(f"{client} MCP is disabled. Hooks will skip this route.")
            lines.append(f"  MCP route: {checks['transport']} ({note})")
        if "review" in checks:
            warnings.append(checks.get("conflict") or f"{client}: Review {checks['review']} and global MCP configuration.")
        elif not checks.get("mcp") and installed:
            warnings.append(f"{client}: hooks configured without an active MCP registration.")
        for event in ((*events, "Queued") if events else ()):
            seen = next((r for r in history if r["client"] == client and r["event"] == event), None)
            if seen:
                lines.append("  " + wm_hooks.summary(seen))
            elif event in installed:
                lines.append(f"  {event}: configured, no event observed")
    transports = {}
    for c in wm_clients.FILES:
        checks = config.get(c, {})
        if "review" in checks:
            continue
        if not checks.get("mcp"):
            continue
        t = checks.get("transport") or "stdio"
        if t in ("loopback-http", "stdio"):
            transports[c] = t
    http_clients = [c for c, t in transports.items() if t == "loopback-http"]
    stdio_clients = [c for c, t in transports.items() if t == "stdio"]
    if http_clients and stdio_clients:
        warnings.append(
            "mixed MCP transports ("
            + "/".join(http_clients)
            + " uses loopback-http while "
            + "/".join(stdio_clients)
            + " uses local stdio); verify both clients share the same database."
        )
    identities = {}
    if http_clients:
        import wm_antigravity as ag

        probed = {}
        for c in http_clients:
            try:
                ep = ag.endpoint(root) if c == "antigravity" else ag.codex_endpoint(root)
                if not isinstance(ep, str):
                    if ep not in probed:
                        probed[ep] = ag.remote_store_id(ep)
                    if probed[ep]:
                        identities[c] = probed[ep]
            except (ValueError, TypeError, OSError):
                pass
            if c not in identities:
                warnings.append(f"{c}: HTTP store unavailable or unverified. Check /healthz and restart the local service.")
        if len(set(identities.values())) > 1:
            warnings.append("HTTP clients point to different stores. Check global MCP configuration.")
        if local_id and any(sid != local_id for sid in identities.values()):
            warnings.append("CLI and HTTP use different stores. Check WORKSPACE_MEMORY_DB / DSH_RAG_DB and the server project root before saving.")
    if local_id:
        identities["cli"] = local_id
        lines.append("Verified stores: " + ", ".join(f"{c}={sid[:8]}" for c, sid in identities.items()))
    if history:
        lines.append("Note: hook counts reflect returned context only; model adoption is unknown.")
    else:
        lines.append("Hook activity: none observed yet for this project.")
    lines.extend("Warning: " + warning for warning in warnings)
    return {
        "matched": True,
        "project": name,
        "root": str(root),
        "handoff": handoff,
        "clients": config,
        "store_ids": identities,
        "warnings": warnings,
        "activity": history,
        "text": "\n".join(lines),
    }


def demo():
    """Exercise the real CLI and hooks with an isolated workspace and store."""
    with tempfile.TemporaryDirectory(prefix="wm-demo-") as tmp:
        base = Path(tmp).resolve()
        shop = base / "projects" / "shop"
        shop.mkdir(parents=True)
        (shop / "README.md").write_text("# Checkout retries", encoding="utf8")
        (shop / "src").mkdir()
        payment = shop / "src/pay.py"
        payment.write_text("def retry(order): pass\n", encoding="utf8")
        (base / "home").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DSH_RAG_", "WORKSPACE_MEMORY_", "GIT_"))}
        env.update(
            HOME=str(base / "home"),
            USERPROFILE=str(base / "home"),
            CODEX_HOME=str(base / "home/.codex"),
            GIT_CEILING_DIRECTORIES=str(base),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            WORKSPACE_MEMORY_PROJECTS_ROOT=str(shop.parent),
            WORKSPACE_MEMORY_DATA=str(base / "data"),
            WORKSPACE_MEMORY_DB=str(base / "demo.db"),
            WORKSPACE_MEMORY_HANDOFFS_ROOT=str(base / "cards"),
            PYTHONIOENCODING="utf-8",
        )

        def invoke(*args, event=None, requests=None):
            module = "server.py" if requests else "cli.py"
            data = "\n".join(map(json.dumps, requests)) + "\n" if requests else json.dumps(event)
            result = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).with_name(module)), *args],
                check=False,
                cwd=shop,
                env=env,
                input=data.encode(),
                capture_output=True,
                timeout=15,
            )
            if result.returncode:
                raise ValueError(f"Demo step failed: {args[0] if args else module}")
            return json.loads(result.stdout) if event else result.stdout.decode("utf-8")

        # Keep the demo usable without Git. Where available, exercise an actual
        # committed checkout so the second handoff can verify a changed path.
        has_git = bool(shutil.which("git"))
        if has_git:
            for args in (
                ["init", "-q"], ["add", "src/pay.py", "README.md"],
                ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Set up checkout retries"],
            ):
                result = subprocess.run(["git", *args], cwd=shop, env=env, capture_output=True, timeout=6)
                if result.returncode:
                    has_git = False
                    break
        invoke("setup", "antigravity")
        task = "Test checkout retries after a timeout."
        question = "Who confirms the retry timeout threshold?"
        rule = "Reuse the idempotency key on every retry."
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "codex-demo", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        for tool, payload in [
            ("checkpoint_put", {"goal": "Avoid duplicate charges.", "next": [task],
                                "open_questions": [question], "worktree": str(shop), "actor": "codex-demo"}),
            ("remember", {"kind": "decision", "title": "Payments", "content": rule, "paths": ["src/pay*.py"]}),
        ]:
            requests.append({"jsonrpc": "2.0", "id": len(requests), "method": "tools/call",
                             "params": {"name": tool, "arguments": {"project": "shop", **payload}}})
        replies = [json.loads(line) for line in invoke(requests=requests).splitlines()]
        if len(replies) != 3 or any("error" in r or r.get("result", {}).get("isError") for r in replies):
            raise ValueError("Demo MCP handshake or write failed.")
        handoff_file = shop / "HANDOFF.md"
        rev1 = hashlib.sha256(handoff_file.read_bytes()).hexdigest()

        def hook(name, session="demo"):
            return invoke("antigravity-hook", event={
                "cwd": str(shop), "conversationId": session, "hookEventName": name,
                "toolCall": {"name": "edit_file", "args": {"Path": str(payment)}},
            })

        start = hook("SessionStart")
        hook("PreToolUse")
        first = hook("PreInvocation")
        repeat = hook("PreToolUse") or hook("PreInvocation")
        if task not in str(start) or question not in str(start) or rule not in str(first) or repeat:
            raise ValueError("Demo handoff, path match or suppression check failed.")
        payment.write_text("def retry(order): return order.payment_key\n", encoding="utf8")
        changed = str(hook("SessionStart", "new-session"))
        if "Verify this handoff" not in changed or (has_git and "src/pay.py" not in changed):
            raise ValueError("Demo did not flag the edited checkout.")
        merge_requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "merge-demo", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "checkpoint_put",
                "arguments": {
                    "project": "shop", "worktree": str(shop), "expected_revision": rev1,
                    "done": ["Reused payment_key in src/pay.py"], "actor": "antigravity-demo",
                }}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "checkpoint_put",
                "arguments": {
                    "project": "shop", "worktree": str(shop), "expected_revision": rev1,
                    "validation": ["pytest tests/test_pay.py passed"], "actor": "claude-demo",
                }}},
        ]
        merge_replies = [json.loads(line) for line in invoke(requests=merge_requests).splitlines()]
        if len(merge_replies) != 3 or any("error" in r or r.get("result", {}).get("isError") for r in merge_replies):
            raise ValueError("Demo concurrent checkpoint write failed.")
        merged_sc = merge_replies[2].get("result", {}).get("structuredContent", {})
        merged_text = handoff_file.read_text(encoding="utf8")
        if (
            merged_sc.get("auto_merged") is not True
            or "Reused payment_key in src/pay.py" not in merged_text
            or "pytest tests/test_pay.py passed" not in merged_text
        ):
            raise ValueError("Demo 3-way auto-merge check failed.")
        edited = merged_text.replace("Avoid duplicate charges.", "Avoid duplicate charges (human review).")
        if edited == merged_text:
            raise ValueError("Demo handoff goal missing before manual edit check.")
        handoff_file.write_text(edited, encoding="utf8")
        rev_human = hashlib.sha256(handoff_file.read_bytes()).hexdigest()
        drift_requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "codex-demo", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "checkpoint_put",
                "arguments": {
                    "project": "shop", "worktree": str(shop), "expected_revision": rev_human,
                    "done": ["Late partial write"], "actor": "codex-demo",
                }}},
        ]
        drift_replies = [json.loads(line) for line in invoke(requests=drift_requests).splitlines()]
        drift_reply = drift_replies[1] if len(drift_replies) == 2 else {}
        after_drift = handoff_file.read_text(encoding="utf8")
        if (
            not ("error" in drift_reply or drift_reply.get("result", {}).get("isError"))
            or "Avoid duplicate charges (human review)." not in after_drift
            or "Late partial write" in after_drift
        ):
            raise ValueError("Demo manual edit protection check failed.")
        print(
            "shop  /  simulated clients · real MCP + hooks",
            "1  Codex saved a handoff and a rule for src/pay*.py.",
            f"2  Antigravity picked up the next step: {task}",
            f"   Open question: {question}",
            f"3  Edit src/pay.py → next model turn: {rule}",
            "4  Repeat edit: duplicate suppressed. 0 extra context bytes.",
            "5  New session: review src/pay.py. It changed after the handoff.",
            "6  Concurrent update: Claude sent validation on the old revision → 3-way auto-merge kept both agents' updates.",
            "7  Manual edit to HANDOFF.md: stale partial agent write blocked; human edit preserved.",
            "\nTry your own project: uvx workspace-memory setup --dry-run",
            sep="\n",
        )
    return 0
