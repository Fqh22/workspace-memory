"""Local hook context, per-session suppression and content-free diagnostics."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

import freshness
import projects
import wm_antigravity as ag
from mcp_tools import tracked_files_from_cp
from store import DB_PATH, Store

EVENTS = ("SessionStart", "PreToolUse")
PATCH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)
_COMMIT_RE = re.compile(r"commit:\s*([0-9a-f]{7,40})\b")
_PATHS_RE = re.compile(r"paths:\s*([^|\n]+)")


def _key(*items):
    return hashlib.sha256(repr(items).encode()).hexdigest()


def _state():
    return DB_PATH.with_name(DB_PATH.name + ".hooks.sqlite3")


def _fingerprint(m):
    return (
        _key(m)
        if isinstance(m, str)
        else _key(m.id, m.title, m.content, m.updated_at, m.meta.get("paths"))
    )


def _record(project, client, name, session, hits, reset=False, defer_seen=False, pending_ids=None):
    """Serialize decisions across hook processes. Keep no paths, prompts or raw IDs."""
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session)
    pending_set = set(pending_ids or ())
    with closing(sqlite3.connect(_state(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS seen (
            session TEXT, decision TEXT, ts INTEGER, PRIMARY KEY(session,decision))""")
        db.execute("""CREATE TABLE IF NOT EXISTS activity (
            project TEXT, client TEXT, event TEXT, last_seen INTEGER,
            calls INTEGER, sent INTEGER, skipped INTEGER, PRIMARY KEY(project,client,event))""")
        db.execute("DELETE FROM seen WHERE ts < ?", (now - 86400 * 7,))
        if reset:
            db.execute("DELETE FROM seen WHERE session=?", (token,))
            db.execute("CREATE TABLE IF NOT EXISTS pending_refs (session TEXT PRIMARY KEY, refs TEXT, ts INTEGER)")
            db.execute("DELETE FROM pending_refs WHERE session=?", (token,))
        unique = []
        for path, m in hits:
            fingerprint = _fingerprint(m)
            mid = ag.extract_id(m) if isinstance(m, str) else getattr(m, "id", None)
            if not session:
                unique.append((path, m))
            elif defer_seen:
                already_seen = db.execute(
                    "SELECT 1 FROM seen WHERE session=? AND decision=?", (token, fingerprint)
                ).fetchone()
                if not already_seen and (mid is None or mid not in pending_set):
                    unique.append((path, m))
            elif db.execute(
                "INSERT OR IGNORE INTO seen VALUES (?,?,?)", (token, fingerprint, now)
            ).rowcount:
                unique.append((path, m))
        db.execute(
            """INSERT INTO activity VALUES (?,?,?,?,1,?,?)
            ON CONFLICT(project,client,event) DO UPDATE SET
            last_seen=excluded.last_seen, calls=calls+1, sent=sent+excluded.sent,
            skipped=skipped+excluded.skipped""",
            (project, client, name, now, len(unique), len(hits) - len(unique)),
        )
        return unique


def _mark_seen(project, client, session, items):
    """Commit delivered decision fingerprints to `seen` after PreInvocation succeeds."""
    if not session or not items:
        return
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session)
    with closing(sqlite3.connect(_state(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS seen (
            session TEXT, decision TEXT, ts INTEGER, PRIMARY KEY(session,decision))""")
        for item in items:
            db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (token, _fingerprint(item), now))


def summary(row):
    last = datetime.fromtimestamp(row["last_seen"]).astimezone().isoformat(timespec="seconds")
    detail = f"{row['event']}: {row['calls']} calls, last {last}"
    if row["event"] == "PreToolUse":
        detail += f", {row['sent']} matches sent, {row['skipped']} duplicates suppressed"
    return detail


def activity(project):
    if not _state().is_file():
        return []
    try:
        return _read_activity(project)
    except sqlite3.Error:
        return []


def _read_activity(project):
    with closing(sqlite3.connect(_state().resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in db.execute(
                "SELECT client,event,last_seen,calls,sent,skipped FROM activity "
                "WHERE project=? ORDER BY client,event",
                (project,),
            )
        ]


def context(store, project, root, budget=1000):
    pack = store.handoff_pack(project, budget_tokens=budget)
    rev = pack.get("handoffRevision")
    claims = store.active_claims(project, limit=3)
    if not (claims or pack["hasHandoff"] or pack["checkpoint"] or pack["factCount"]):
        return ""
    snap = store.get_snapshot(project, rev) if rev and rev != "missing" else None
    tracked = tracked_files_from_cp((snap or {}).get("checkpoint_meta"))
    fresh = freshness.evaluate_freshness(snap, root, tracked_files=tracked)
    lines = freshness.format_tail(fresh, claims)
    if fresh["state"] != "fresh":
        lines.append("Verify this handoff against the current checkout before relying on it.")
    return "\n".join([*lines, f"expected_revision: {rev}", pack["text"]])


def _targets(event, root):
    tool = event.get("tool_name")
    args = event.get("tool_input") or {}
    if tool == "apply_patch":
        files = PATCH.findall(args.get("command") or "")[:20]
    elif tool in ("Edit", "Write", "MultiEdit"):
        files = [args.get("file_path")]
    else:
        return
    for file in files:
        if not isinstance(file, str) or not file.strip():
            continue
        target = (Path(event["cwd"]) / file.strip()).resolve()
        if target == root or not target.is_relative_to(root):
            continue
        if any(p != root and p.is_relative_to(root) and (p / ".git").exists() for p in target.parents):
            continue
        yield target.relative_to(root).as_posix()


def _store_key(route):
    if route == "stdio":
        return f"stdio:{DB_PATH.resolve()}"
    return f"http:{ag.remote_store_id(route)}"


def _queue_pending(project, client, session, ids, store_key=""):
    """Hold matched memory IDs briefly (no raw text or paths) bound to store identity."""
    clean = [int(i) for i in dict.fromkeys(ids) if isinstance(i, int) and not isinstance(i, bool) and i > 0]
    if not session or not clean:
        return
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session, store_key)
    with closing(sqlite3.connect(_state(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS pending_refs (session TEXT PRIMARY KEY, refs TEXT, ts INTEGER)")
        db.execute("DELETE FROM pending_refs WHERE ts < ?", (now - 600,))
        row = db.execute("SELECT refs FROM pending_refs WHERE session=?", (token,)).fetchone()
        prev = []
        if row and row[0]:
            try:
                prev = [int(x) for x in json.loads(row[0]) if isinstance(x, int) and x > 0]
            except (ValueError, TypeError):
                prev = []
        merged = list(dict.fromkeys([*prev, *clean]))[:6]
        db.execute(
            "INSERT INTO pending_refs VALUES (?,?,?) ON CONFLICT(session) DO UPDATE SET refs=excluded.refs, ts=excluded.ts",
            (token, json.dumps(merged), now),
        )


def _peek_pending(project, client, session, store_key=""):
    """Read pending IDs WITHOUT deleting so transient HTTP failures retry on next PreInvocation."""
    if not session or not _state().is_file():
        return []
    now = int(time.time())
    token = _key(project, client, session, store_key)
    with closing(sqlite3.connect(_state(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS pending_refs (session TEXT PRIMARY KEY, refs TEXT, ts INTEGER)")
        db.execute("DELETE FROM pending_refs WHERE ts < ?", (now - 600,))
        row = db.execute("SELECT refs FROM pending_refs WHERE session=?", (token,)).fetchone()
        if not row:
            return []
        try:
            return [int(x) for x in json.loads(row[0] or "[]") if isinstance(x, int) and x > 0]
        except (ValueError, TypeError):
            return []


def _ack_pending(project, client, session, store_key=""):
    """Remove pending IDs only AFTER re-verification succeeds."""
    if not session or not _state().is_file():
        return
    token = _key(project, client, session, store_key)
    with closing(sqlite3.connect(_state(), timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS pending_refs (session TEXT PRIMARY KEY, refs TEXT, ts INTEGER)")
        db.execute("DELETE FROM pending_refs WHERE session=?", (token,))


def _stale_note_for_patterns(root, item, patterns):
    """Evaluate staleness across concrete paths and glob patterns (bounded)."""
    root_res = root.resolve()
    for raw in patterns:
        p = str(raw).strip().replace("\\", "/")
        if not p:
            continue
        if any(ch in p for ch in "*?["):
            try:
                for match in list(root.glob(p))[:5]:
                    if match.is_file() and match.resolve().is_relative_to(root_res):
                        rel = match.resolve().relative_to(root_res).as_posix()
                        note = _stale_note(root, item, rel)
                        if note:
                            return note
            except (OSError, ValueError):
                continue
        else:
            note = _stale_note(root, item, p)
            if note:
                return note
    return ""


def _resolve_pending(route, root, project, ids):
    """Re-fetch and re-verify queued memory IDs as active before injecting on PreInvocation."""
    if not ids:
        return "", []
    if route != "stdio":
        blocks = ag.remote_by_ids(route, root, project, ids)
        lines = []
        for block in blocks:
            pm = _PATHS_RE.search(block)
            pats = [x.strip() for x in pm.group(1).split(",") if x.strip()] if pm else []
            stale = _stale_note_for_patterns(root, block, pats) if pats else ""
            lines.append(f"{block}\n{stale}" if stale else block)
        return "\n".join(lines), blocks
    store = Store()
    with closing(store._conn):
        if store.normalize_project(project) != project:
            return "", []
        lines = []
        items = []
        for mid in ids:
            m = store.get_memory(mid)
            if not m or m.project != project or m.status != "active":
                continue
            meta_paths = (m.meta or {}).get("paths") or []
            label_path = next((str(p) for p in meta_paths if isinstance(p, str) and p.strip()), "")
            stale = _stale_note_for_patterns(root, m, meta_paths) if meta_paths else ""
            suffix = f" {stale}" if stale else ""
            head = f"{project} / {label_path}{suffix}" if label_path else f"{project}{suffix}"
            lines.append(f"{head}\n- {m.title[:120]}: {m.content[:500]}")
            items.append(m)
            if len(lines) >= 3:
                break
        return "\n".join(lines), items


def _stale_note(root, item, path):
    """Cheap deterministic staleness hint covering committed, uncommitted, and unreachable commits."""
    if not path or any(ch in path for ch in "*?["):
        return ""
    bound_paths = []
    if isinstance(item, str):
        m = _COMMIT_RE.search(item)
        sha = m.group(1) if m else ""
    else:
        meta = getattr(item, "meta", None) or {}
        sha = str(meta.get("source_commit") or "").strip()
        bound_paths = [str(p).strip().replace("\\", "/") for p in (meta.get("paths") or []) if isinstance(p, str)]
    target = root / path
    if not target.exists():
        # Only flag path-missing when the target is an explicitly bound concrete path (not a brand-new file matching a glob).
        if bound_paths and path.replace("\\", "/") not in bound_paths:
            return ""
        return f"[verify: path missing since {sha[:7]}]" if sha else "[verify: path missing]"
    if not sha or not (root / ".git").exists():
        return ""
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "diff", "--quiet", sha, "--", path],
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        )
        if res.returncode == 0:
            return ""
        if res.returncode == 1:
            return f"[verify: path changed since {sha[:7]}]"
        return f"[verify: commit {sha[:7]} unreachable]"
    except (OSError, subprocess.SubprocessError):
        return ""


def _stop_draft(store, project, root, client, session):
    """Generate an idempotent local candidate draft when worktree diverged from published HANDOFF.md."""
    if store.normalize_project(project) != project:
        return False
    _, rev = store.published_handoff(project)
    if not rev or rev == "missing":
        return False
    snap = store.get_snapshot(project, rev)
    if not snap:
        return False
    tracked = tracked_files_from_cp(snap.get("checkpoint_meta"))
    fresh = freshness.evaluate_freshness(snap, root, tracked_files=tracked)
    if fresh.get("state") != "stale":
        return False
    cur = freshness.capture_snapshot(root, actor=f"{client}-stop", tracked_files=tracked)
    fp = _key(rev, cur.get("head_commit"), cur.get("dirty_digest"), fresh.get("summary"))
    cp = store.get_checkpoint(project)
    base_meta = dict(cp.meta) if cp and isinstance(cp.meta, dict) else {}
    notes = list(base_meta.get("next") or [])
    summary_line = f"Review uncommitted/new changes since last handoff ({fresh.get('summary') or 'worktree changed'})."
    if summary_line not in notes:
        notes.insert(0, summary_line)
    base_meta["next"] = notes[:8]
    base_meta["stop_fingerprint"] = fp
    mid = store.checkpoint_draft(
        project,
        base_meta,
        session_id=session,
        source=f"{client}-stop",
        only_if_stop_or_missing=True,
        stop_fingerprint=fp,
    )
    return mid is not None


def hook_output(event, client="claude"):
    if client == "antigravity":
        event = ag.normalize(event)
    name = event.get("hook_event_name")
    cwd = event.get("cwd")
    is_ag_pre_inv = client == "antigravity" and name == "PreInvocation"
    is_stop = name == "Stop" and client in ("antigravity", "claude")
    if (name not in EVENTS and not is_ag_pre_inv and not is_stop) or not isinstance(cwd, str):
        return {}
    project = projects.project_from_cwd(cwd)
    root = projects.project_dir(project) if project else None
    if root is None:
        return {}
    directory = Path(cwd).resolve()
    if not directory.is_relative_to(root):
        return {}
    if any(
        (p / ".git").exists() and p != root and p.is_relative_to(root)
        for p in (directory, *directory.parents)
    ):
        return {}
    session = event.get("session_id")
    if client == "antigravity":
        route = ag.endpoint(root)
        if route == "missing":
            raise ValueError("Antigravity registration missing")
    elif client == "codex":
        cx = ag.codex_endpoint(root)
        route = "stdio" if cx in ("missing", "stdio") else cx
    else:
        route = "stdio"
    if is_ag_pre_inv:
        skey = _store_key(route)
        try:
            ids = _peek_pending(project, client, session, skey)
        except sqlite3.Error:
            return {}
        if not ids:
            return {}
        text, delivered = _resolve_pending(route, root, project, ids)
        try:
            if delivered:
                _mark_seen(project, client, session, delivered)
            _ack_pending(project, client, session, skey)
        except sqlite3.Error:
            pass
        return ag.output(name, text) if text else {}
    if is_stop:
        created_draft = False
        if route == "stdio":
            store = Store()
            with closing(store._conn):
                created_draft = _stop_draft(store, project, root, client, session)
        try:
            _record(project, client, "Stop", session, [("draft", "1")] if created_draft else [])
        except sqlite3.Error:
            pass
        return {}
    if route != "stdio":
        text, hits = ag.remote(route, root, project, name, _targets(event, root))
    else:
        store = Store()
        with closing(store._conn):
            if store.normalize_project(project) != project:
                return {}
            if name == "SessionStart":
                text = context(store, project, root)
                hits = []
            else:
                selected = {}
                for path in dict.fromkeys(_targets(event, root)):
                    for item in store.recall("", project=project, path=path, limit=3):
                        selected.setdefault(item.id, (path, item))
                    if len(selected) >= 3:
                        break
                hits = list(selected.values())[:3]
    try:
        pending_ids = (
            _peek_pending(project, client, session, _store_key(route))
            if client == "antigravity" and name == "PreToolUse"
            else None
        )
        hits = _record(
            project,
            client,
            name,
            session,
            hits,
            reset=name == "SessionStart" and event.get("source") in ("compact", "clear"),
            defer_seen=client == "antigravity" and name == "PreToolUse",
            pending_ids=pending_ids,
        )
    except sqlite3.Error:
        pass  # Diagnostics must never suppress useful context.
    if name == "SessionStart" and event.get("source") in ("compact", "clear") and client == "antigravity":
        try:
            _ack_pending(project, client, session, _store_key(route))
        except sqlite3.Error:
            pass
    if name == "PreToolUse":
        lines = []
        for path, m in hits:
            stale = _stale_note(root, m, path)
            suffix = f" {stale}" if stale else ""
            if isinstance(m, str):
                lines.append(f"{path}{suffix}\n{m}")
            else:
                lines.append(f"{project} / {path}{suffix}\n- {m.title[:120]}: {m.content[:500]}")
        text = "\n".join(lines)
    if not text:
        return {}
    if client == "antigravity":
        if name == "PreToolUse":
            ids = [
                ag.extract_id(m) if isinstance(m, str) else getattr(m, "id", None)
                for _, m in hits
            ]
            try:
                _queue_pending(project, client, session, ids, _store_key(route))
            except sqlite3.Error:
                pass
        return ag.output(name, text)
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}
