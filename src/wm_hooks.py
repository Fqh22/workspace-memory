"""Local hook context, per-session suppression and content-free diagnostics."""

from __future__ import annotations

import hashlib
import re
import sqlite3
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


def _key(*items):
    return hashlib.sha256(repr(items).encode()).hexdigest()


def _state():
    return DB_PATH.with_name(DB_PATH.name + ".hooks.sqlite3")


def _record(project, client, name, session, hits, reset=False):
    """Serialize decisions across hook processes. Keep no paths, prompts or raw IDs."""
    _state().parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    token = _key(project, client, session)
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
        unique = []
        for path, m in hits:
            fingerprint = (
                _key(m)
                if isinstance(m, str)
                else _key(m.id, m.title, m.content, m.updated_at, m.meta.get("paths"))
            )
            if (
                not session
                or db.execute(
                    "INSERT OR IGNORE INTO seen VALUES (?,?,?)", (token, fingerprint, now)
                ).rowcount
            ):
                unique.append((path, m))
        db.execute(
            """INSERT INTO activity VALUES (?,?,?,?,1,?,?)
            ON CONFLICT(project,client,event) DO UPDATE SET
            last_seen=excluded.last_seen, calls=calls+1, sent=sent+excluded.sent,
            skipped=skipped+excluded.skipped""",
            (project, client, name, now, len(unique), len(hits) - len(unique)),
        )
        return unique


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


def hook_output(event, client="claude"):
    if client == "antigravity":
        event = ag.normalize(event)
    name = event.get("hook_event_name")
    cwd = event.get("cwd")
    if name not in EVENTS or not isinstance(cwd, str):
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
    route = ag.endpoint(root) if client == "antigravity" else "stdio"
    if route == "missing":
        raise ValueError("Antigravity registration missing")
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
        hits = _record(
            project,
            client,
            name,
            session,
            hits,
            reset=name == "SessionStart" and event.get("source") in ("compact", "clear"),
        )
    except sqlite3.Error:
        pass  # Diagnostics must never suppress useful context.
    if name == "PreToolUse":
        text = "\n".join(
            (
                f"{path}\n{m}"
                if isinstance(m, str)
                else f"{project} / {path}\n- {m.title[:120]}: {m.content[:500]}"
            )
            for path, m in hits
        )
    if not text:
        return {}
    if client == "antigravity":
        return ag.output(name, text)
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}
