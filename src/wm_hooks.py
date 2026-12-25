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
from itertools import islice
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


def _state(db_path=DB_PATH):
    return db_path.with_name(db_path.name + ".hooks.sqlite3")


def _open_state_rw(path: Path, timeout: float = 1.0) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=timeout)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=1000")
        db.execute("PRAGMA temp_store=MEMORY")
    except sqlite3.Error:
        pass
    return db


def record_publication(db_path, project, status, merged):
    """Count only confirmed MCP outcomes. Keep no revisions, actors or card content."""
    if not project or status not in ("synced", "conflict"):
        return
    day = int(time.time()) // 86400
    with closing(_open_state_rw(_state(db_path), timeout=0.5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS publication_days (
            project TEXT, day INTEGER, synced INTEGER, merged INTEGER, conflicts INTEGER,
            PRIMARY KEY(project,day))""")
        db.execute(
            """INSERT INTO publication_days VALUES (?,?,?,?,?)
            ON CONFLICT(project,day) DO UPDATE SET synced=synced+excluded.synced,
            merged=merged+excluded.merged, conflicts=conflicts+excluded.conflicts""",
            (project, day, int(status == "synced"), int(status == "synced" and merged), int(status == "conflict")),
        )
        db.execute("DELETE FROM publication_days WHERE day < ?", (day - 6,))


def publication_stats(project):
    totals = {"synced": 0, "merged": 0, "conflicts": 0}
    if _state().is_file():
        day = int(time.time()) // 86400
        try:
            with closing(sqlite3.connect(_state().resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                row = db.execute(
                    "SELECT SUM(synced), SUM(merged), SUM(conflicts) FROM publication_days "
                    "WHERE project=? AND day BETWEEN ? AND ?", (project, day - 6, day),
                ).fetchone()
                totals = {key: value or 0 for key, value in zip(totals, row)}
        except sqlite3.Error:
            pass  # An older hooks database may have no publication table yet.
    return totals


def _fingerprint(m):
    return (
        _key(m)
        if isinstance(m, str)
        else _key(m.id, m.title, m.content, m.updated_at, m.meta.get("paths"))
    )


def _count(db, project, client, name, sent, skipped=0):
    db.execute("""CREATE TABLE IF NOT EXISTS activity (
        project TEXT, client TEXT, event TEXT, last_seen INTEGER,
        calls INTEGER, sent INTEGER, skipped INTEGER, PRIMARY KEY(project,client,event))""")
    db.execute(
        """INSERT INTO activity VALUES (?,?,?,?,1,?,?)
        ON CONFLICT(project,client,event) DO UPDATE SET
        last_seen=excluded.last_seen, calls=calls+1, sent=sent+excluded.sent,
        skipped=skipped+excluded.skipped""",
        (project, client, name, int(time.time()), sent, skipped),
    )


def _record(project, client, name, session, hits, reset=False, defer_seen=False, pending_ids=None):
    """Serialize decisions across hook processes. Keep no paths, prompts or raw IDs."""
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session)
    pending_set = set(pending_ids or ())
    with closing(_open_state_rw(_state(), timeout=1.0)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS seen (
            session TEXT, decision TEXT, ts INTEGER, PRIMARY KEY(session,decision))""")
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
        _count(db, project, client, name, 0 if defer_seen else len(unique), len(hits) - len(unique))
        return unique


def summary(row):
    last = datetime.fromtimestamp(row["last_seen"]).astimezone().isoformat(timespec="seconds")
    detail = f"{row['event']}: {row['calls']} calls, last {last}"
    if row["event"] == "PreToolUse":
        if row["client"] != "antigravity":
            detail += f", {row['sent']} reminders returned"
        detail += f", {row['skipped']} duplicates suppressed"
    elif row["event"] == "Queued":
        detail += f", {row['sent']} queued, {row['skipped']} over capacity"
    elif row["event"] == "PreInvocation":
        detail += f", {row['sent']} reminders returned, {row['skipped']} no longer active"
    elif row["event"] == "Stop":
        detail += f", {row['sent']} drafts created"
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


def context(store, project, root, budget=1000, *, human=False):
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
    if pack.get("draft"):
        lines.append(f"Unpublished draft available. Review with uvx workspace-memory draft --project \"{project}\"")
    if human:
        import card

        body = pack["text"].split("\n", 2)[-1]
        for b_hdr in card.ALL_BASELINE_HEADERS:
            if body.startswith(b_hdr + "Initial repository inventory."):
                body = body.partition("\n\n")[2]
                break
        for c_hdr in card.ALL_CARD_HEADERS:
            body = body.removeprefix(c_hdr)
        return "\n".join([project, *lines, "", body.strip()])
    return "\n".join([*lines, f"expected_revision: {rev}", pack["text"]])


def preview_path(store, project, root, filename):
    paths = list(_targets({"tool_name": "Edit", "cwd": str(root),
                           "tool_input": {"file_path": filename}}, root))
    if not paths:
        raise ValueError("Choose a path within this project, outside nested repositories.")
    path = paths[0]
    items = store.recall("", project=project, path=path, limit=3, record_usage=False)
    lines = [f"\n{path} · {len(items)} matching decision(s) · local preview"]
    for item in items:
        note = _stale_note(root, item, path)
        patterns = ", ".join(item.meta.get("paths", []))
        lines.append(f"- {item.title[:120]}: {item.content[:500]}\n  {patterns} {note}".rstrip())
    return "\n".join(lines)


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
    identity = ag.remote_store_id(route)
    if not identity:
        raise ValueError("Unable to verify HTTP store identity")
    return f"http:{identity}"


def _queue_pending(project, client, session, ids, store_key=""):
    """Hold matched memory IDs briefly (no raw text or paths) bound to store identity."""
    clean = [int(i) for i in dict.fromkeys(ids) if isinstance(i, int) and not isinstance(i, bool) and i > 0]
    if not session or not clean:
        return
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session, store_key)
    with closing(_open_state_rw(_state(), timeout=1.0)) as db, db:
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
        candidates = list(dict.fromkeys([*prev, *clean]))
        merged = candidates[:6]
        _count(db, project, client, "Queued", len(merged) - len(prev), len(candidates) - len(merged))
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
    with closing(_open_state_rw(_state(), timeout=1.0)) as db, db:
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


def _ack_pending(project, client, session, store_key="", batch=None, delivered=()):
    """Remove pending IDs only AFTER re-verification succeeds."""
    if not session or not _state().is_file():
        return
    token = _key(project, client, session, store_key)
    with closing(_open_state_rw(_state(), timeout=1.0)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS pending_refs (session TEXT PRIMARY KEY, refs TEXT, ts INTEGER)")
        if batch:
            row = db.execute("SELECT refs FROM pending_refs WHERE session=?", (token,)).fetchone()
            current = json.loads(row[0]) if row else []
            if current[:len(batch)] != batch:
                return False  # Another invocation consumed the same batch.
            seen_token = _key(project, client, session)
            for item in delivered:
                db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)",
                           (seen_token, _fingerprint(item), int(time.time())))
            _count(db, project, client, "PreInvocation", len(delivered), len(batch) - len(delivered))
            rest = current[len(batch):]
            if rest:
                db.execute("UPDATE pending_refs SET refs=? WHERE session=?", (json.dumps(rest), token))
                return True
        db.execute("DELETE FROM pending_refs WHERE session=?", (token,))
        return True


def _stale_note_for_patterns(root, item, patterns):
    """Evaluate staleness across concrete paths and glob patterns (bounded)."""
    root_res = root.resolve()
    for raw in patterns:
        p = str(raw).strip().replace("\\", "/")
        if not p or Path(p).anchor or ".." in Path(p).parts:
            continue
        if any(ch in p for ch in "*?["):
            try:
                for match in islice(root.glob(p), 5):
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
    fp = _key(rev, cur.get("head_commit"), cur.get("dirty_digest"))
    cp = store.get_checkpoint(project)
    base_meta = dict(cp.meta) if cp and isinstance(cp.meta, dict) else {}
    notes = list(base_meta.get("next") or [])
    changes = [str(p)[:100] for p in fresh.get("changed_files", [])[:5]]
    if fresh.get("commits_behind"):
        changes.insert(0, f"{fresh['commits_behind']} new commit(s)")
    summary_line = f"Review uncommitted/new changes since last handoff ({', '.join(changes) or 'worktree changed'})."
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
    targets = []
    if name == "PreToolUse":
        targets = list(dict.fromkeys(_targets(event, root)))
        if not targets:
            return {}
    if client == "antigravity":
        route = ag.endpoint(root)
        if route == "missing":
            raise ValueError("Antigravity registration missing")
    elif client == "codex":
        cx = ag.codex_endpoint(root)
        if cx == "disabled" or (cx == "missing" and (root / ".codex/hooks.json").is_file()):
            return {}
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
        batch = ids[:3]
        text, delivered = _resolve_pending(route, root, project, batch)
        try:
            if not _ack_pending(project, client, session, skey, batch, delivered):
                return {}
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
            with closing(_open_state_rw(_state(), timeout=1.0)) as db, db:
                _count(db, project, client, "Stop", int(created_draft))
        except sqlite3.Error:
            pass
        return {}
    if route != "stdio":
        text, hits = ag.remote(route, root, project, name, targets)
    else:
        store = Store()
        with closing(store._conn):
            if store.normalize_project(project) != project:
                return {}
            if name == "SessionStart":
                text = context(store, project, root)
                hits = []
            else:
                hits = ag.select_rules(
                    (path, store.recall("", project=project, path=path, limit=3)) for path in targets
                )
    try:
        queue_key = _store_key(route) if client == "antigravity" and name == "PreToolUse" and hits else ""
        pending_ids = _peek_pending(project, client, session, queue_key) if queue_key else None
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
                if queue_key:
                    _queue_pending(project, client, session, ids, queue_key)
            except sqlite3.Error:
                pass
        return ag.output(name, text)
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}
