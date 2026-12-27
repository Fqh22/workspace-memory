"""Content-free SQLite diagnostics for hook activity and MCP publication counts."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path


def state_path_for(db_path: Path) -> Path:
    return db_path.with_name(db_path.name + ".hooks.sqlite3")


def open_state_rw(path: Path, timeout: float = 1.0) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=timeout)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=1000")
        db.execute("PRAGMA temp_store=MEMORY")
    except sqlite3.Error:
        pass
    return db


def ensure_publication_table(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS publication_days (
        project TEXT, day INTEGER, synced INTEGER, merged INTEGER, conflicts INTEGER,
        manual INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, PRIMARY KEY(project,day))""")
    cols = {r[1] for r in db.execute("PRAGMA table_info(publication_days)").fetchall()}
    for col in ("manual", "failed"):
        if col not in cols:
            db.execute(f"ALTER TABLE publication_days ADD COLUMN {col} INTEGER DEFAULT 0")


def record_publication(db_path: Path, project: str, status: str, merged: bool) -> None:
    """Count confirmed MCP outcomes (incl. manual/failed). Keep no revisions, actors or card content."""
    if not project or status not in ("synced", "conflict", "manual", "failed"):
        return
    day = int(time.time()) // 86400
    with closing(open_state_rw(state_path_for(db_path), timeout=0.5)) as db, db:
        ensure_publication_table(db)
        db.execute(
            """INSERT INTO publication_days (project, day, synced, merged, conflicts, manual, failed)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(project,day) DO UPDATE SET
            synced=synced+excluded.synced, merged=merged+excluded.merged,
            conflicts=conflicts+excluded.conflicts, manual=manual+excluded.manual,
            failed=failed+excluded.failed""",
            (
                project, day, int(status == "synced"), int(status == "synced" and merged),
                int(status == "conflict"), int(status == "manual"), int(status == "failed"),
            ),
        )
        db.execute("DELETE FROM publication_days WHERE day < ?", (day - 6,))


def publication_stats(state_file: Path, project: str) -> dict[str, int]:
    totals = {"synced": 0, "merged": 0, "conflicts": 0, "manual": 0, "failed": 0}
    if state_file.is_file():
        day = int(time.time()) // 86400
        try:
            with closing(sqlite3.connect(state_file.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                cols = {r[1] for r in db.execute("PRAGMA table_info(publication_days)").fetchall()}
                if "manual" in cols and "failed" in cols:
                    row = db.execute(
                        "SELECT SUM(synced), SUM(merged), SUM(conflicts), SUM(manual), SUM(failed) "
                        "FROM publication_days WHERE lower(project)=lower(?) AND day BETWEEN ? AND ?",
                        (project, day - 6, day),
                    ).fetchone()
                    totals = {key: value or 0 for key, value in zip(totals, row)}
                else:
                    row = db.execute(
                        "SELECT SUM(synced), SUM(merged), SUM(conflicts) FROM publication_days "
                        "WHERE lower(project)=lower(?) AND day BETWEEN ? AND ?",
                        (project, day - 6, day),
                    ).fetchone()
                    for key, value in zip(("synced", "merged", "conflicts"), row):
                        totals[key] = value or 0
        except sqlite3.Error:
            pass
    return totals


def count_event(db: sqlite3.Connection, project: str, client: str, name: str, sent: int, skipped: int = 0) -> None:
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


def summary(row: dict) -> str:
    last = datetime.fromtimestamp(row["last_seen"]).astimezone().isoformat(timespec="seconds")
    detail = f"{row['event']}: {row['calls']} calls, last {last}"
    if row["event"] == "SessionStart" and row["sent"]:
        detail += f", {row['sent']} context returned"
    elif row["event"] == "PreToolUse":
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


def read_activity(state_file: Path, project: str) -> list[dict]:
    if not state_file.is_file():
        return []
    try:
        with closing(sqlite3.connect(state_file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row)
                for row in db.execute(
                    "SELECT client,event,last_seen,calls,sent,skipped FROM activity "
                    "WHERE lower(project)=lower(?) ORDER BY client,event",
                    (project,),
                )
            ]
    except sqlite3.Error:
        return []
