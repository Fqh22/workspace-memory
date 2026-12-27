"""Portable project export/import bundle (JSON) with optional redaction."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import card as card_mod
import envcfg
import projects as projects_mod
import schema

BUNDLE_FORMAT = "workspace-memory-bundle/v1"
EXPORT_KINDS = ("decision", "pitfall", "fact", "todo", "note", "changelog")

_HOME_WIN = str(Path.home()).replace("/", "\\").rstrip("\\")
_HOME_POSIX = str(Path.home()).replace("\\", "/").rstrip("/")

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"[A-Za-z]:\\Users\\[^\\/:*?\"<>|\r\n]+", re.IGNORECASE), "<USER_HOME>"),
    (re.compile(r"[A-Za-z]:/Users/[^/:*?\"<>|\r\n]+", re.IGNORECASE), "<USER_HOME>"),
    (re.compile(r"/(?:Users|home)/[^/\s'\"]+"), "<USER_HOME>"),
)


def _redact_text(text: str) -> str:
    out = text
    for home in (_HOME_WIN, _HOME_POSIX):
        if home and len(home) >= 4:
            out = re.sub(re.escape(home), "<USER_HOME>", out, flags=re.IGNORECASE)
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _redact_text(obj)
    if isinstance(obj, list):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v) for k, v in obj.items()}
    return obj


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".wm-bundle-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(raw)
        projects_mod._replace_with_retry(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def export_project(
    store: Any,
    project: str,
    output_path: str | Path,
    *,
    redact: bool = True,
    include_superseded: bool = False,
) -> dict[str, Any]:
    """Export a project's portable memories, checkpoint, HANDOFF.md, and recent snapshots."""
    norm = store.normalize_project(project)
    if not norm:
        raise ValueError("project is required")
    statuses = ("active", "superseded") if include_superseded else ("active",)
    k_ph = ",".join("?" * len(EXPORT_KINDS))
    s_ph = ",".join("?" * len(statuses))
    with store._lock:
        rows = store._conn.execute(
            f"""SELECT kind, title, content, meta_json, status, session_id, source, created_at, updated_at
                FROM memories
                WHERE project=? AND kind IN ({k_ph}) AND status IN ({s_ph})
                ORDER BY id ASC""",
            (norm, *EXPORT_KINDS, *statuses),
        ).fetchall()
        snap_rows = store._conn.execute(
            """SELECT revision, kind, worktree, branch, head_commit, dirty_digest,
                      detail_json, actor, captured_at
               FROM handoff_snapshots
               WHERE project=?
               ORDER BY captured_at DESC
               LIMIT 5""",
            (norm,),
        ).fetchall()

    memories: list[dict[str, Any]] = []
    for r in rows:
        try:
            meta = json.loads(r["meta_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except ValueError:
            meta = {}
        memories.append({
            "kind": r["kind"],
            "title": r["title"],
            "content": r["content"],
            "meta": meta,
            "status": r["status"],
            "session_id": r["session_id"],
            "source": r["source"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        })

    cp = store.get_checkpoint(norm)
    checkpoint_obj = None
    if cp is not None:
        checkpoint_obj = {
            "meta": dict(cp.meta) if isinstance(cp.meta, dict) else {},
            "source": cp.source,
            "created_at": cp.created_at,
            "updated_at": cp.updated_at,
        }

    published, rev = store.published_handoff(norm)
    handoff_obj = None
    if published is not None:
        handoff_obj = {
            "markdown": published,
            "revision": rev,
            "managed": projects_mod.is_managed_checkpoint_handoff(published),
        }

    snapshots: list[dict[str, Any]] = []
    for sr in snap_rows:
        try:
            detail = json.loads(sr["detail_json"] or "{}")
            if not isinstance(detail, dict):
                detail = {}
        except ValueError:
            detail = {}
        snapshots.append({
            "revision": sr["revision"],
            "kind": sr["kind"],
            "worktree": sr["worktree"],
            "branch": sr["branch"],
            "head_commit": sr["head_commit"],
            "dirty_digest": sr["dirty_digest"],
            "detail": detail,
            "actor": sr["actor"],
            "captured_at": sr["captured_at"],
        })

    payload: dict[str, Any] = {
        "format": BUNDLE_FORMAT,
        "exported_at": schema.now_iso(),
        "project": norm,
        "redacted": bool(redact),
        "include_superseded": bool(include_superseded),
        "memories": memories,
        "checkpoint": checkpoint_obj,
        "handoff": handoff_obj,
        "snapshots": snapshots,
    }
    if redact:
        orig_md = handoff_obj["markdown"] if handoff_obj else None
        orig_rev = handoff_obj["revision"] if handoff_obj else None
        payload["memories"] = _redact_obj(payload["memories"])
        payload["checkpoint"] = _redact_obj(payload["checkpoint"])
        payload["handoff"] = _redact_obj(payload["handoff"])
        payload["snapshots"] = _redact_obj(payload["snapshots"])
        if orig_md is not None and payload["handoff"] is not None:
            new_md = str(payload["handoff"]["markdown"])
            if new_md != orig_md:
                new_rev = hashlib.sha256(new_md.encode("utf-8")).hexdigest()
                payload["handoff"]["revision"] = new_rev
                if orig_rev:
                    for snap in payload["snapshots"]:
                        if isinstance(snap, dict) and snap.get("revision") == orig_rev:
                            snap["revision"] = new_rev

    out_path = Path(output_path)
    _atomic_write_json(out_path, payload)
    return {
        "ok": True,
        "format": BUNDLE_FORMAT,
        "project": norm,
        "path": str(out_path),
        "memories": len(memories),
        "hasCheckpoint": checkpoint_obj is not None,
        "hasHandoff": handoff_obj is not None,
        "snapshots": len(snapshots),
        "redacted": bool(redact),
    }


def _checkpoint_semantic_equal(cur_meta: dict[str, Any], incoming_meta: dict[str, Any]) -> bool:
    skip = ("updated_at", "published_revision")
    a = {k: v for k, v in cur_meta.items() if k not in skip}
    b = {k: v for k, v in incoming_meta.items() if k not in skip}
    return json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(b, ensure_ascii=False, sort_keys=True)


def _handoff_matches_checkpoint(project: str, handoff_md: str, cp_meta: dict[str, Any]) -> bool:
    parts = projects_mod.checkpoint_handoff_parts(handoff_md)
    if parts is None:
        return False
    disk_base, disk_card = parts
    exp_base = str(cp_meta.get("baseline") or "").strip()
    if disk_base.strip() != exp_base:
        return False
    cur_lang = envcfg.lang()
    for candidate_lang in ("zh", "en"):
        old_ws = os.environ.get("WORKSPACE_MEMORY_LANG")
        old_dsh = os.environ.get("DSH_RAG_LANG")
        try:
            os.environ["WORKSPACE_MEMORY_LANG"] = candidate_lang
            os.environ["DSH_RAG_LANG"] = candidate_lang
            if disk_card.strip() == card_mod.render_card(project, cp_meta).strip():
                return True
        finally:
            if old_ws is None:
                os.environ.pop("WORKSPACE_MEMORY_LANG", None)
            else:
                os.environ["WORKSPACE_MEMORY_LANG"] = old_ws
            if old_dsh is None:
                os.environ.pop("DSH_RAG_LANG", None)
            else:
                os.environ["DSH_RAG_LANG"] = old_dsh
    _ = cur_lang
    return False


def _set_checkpoint_published_revision(store: Any, project: str, revision: str | None) -> None:
    cp = store.get_checkpoint(project)
    if cp is None:
        return
    meta = dict(cp.meta) if isinstance(cp.meta, dict) else {}
    if revision:
        meta["published_revision"] = revision
    else:
        meta.pop("published_revision", None)
    with store._lock:
        try:
            store._conn.execute(
                "UPDATE memories SET meta_json=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False, sort_keys=True), cp.id),
            )
            store._conn.commit()
        except Exception:
            store._conn.rollback()
            raise


def import_project(
    store: Any,
    bundle_path: str | Path,
    *,
    target_project: str | None = None,
    write_handoff: bool = False,
    dry_run: bool = False,
    force: bool = False,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Import a workspace-memory-bundle/v1 JSON archive idempotently."""
    bpath = Path(bundle_path)
    data = json.loads(bpath.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != BUNDLE_FORMAT:
        raise ValueError(f"Unsupported bundle format: expected {BUNDLE_FORMAT!r}")

    source_project = str(data.get("project") or "").strip()
    project = store.normalize_project((target_project or source_project).strip())
    if not project:
        raise ValueError("Target project could not be determined")

    raw_memories = data.get("memories") or []
    if not isinstance(raw_memories, list):
        raise ValueError("Invalid bundle: 'memories' must be a list")
    raw_cp = data.get("checkpoint")
    cp_meta = raw_cp.get("meta") if isinstance(raw_cp, dict) and isinstance(raw_cp.get("meta"), dict) else None
    raw_handoff = data.get("handoff")
    handoff_md = (
        raw_handoff.get("markdown")
        if isinstance(raw_handoff, dict) and isinstance(raw_handoff.get("markdown"), str)
        else None
    )
    raw_snaps = data.get("snapshots") or []
    if not isinstance(raw_snaps, list):
        raw_snaps = []

    if dry_run:
        would_create = 0
        with store._lock:
            for item in raw_memories:
                if not isinstance(item, dict):
                    continue
                title = (str(item.get("title") or "")).strip()[:200] or ("(无标题)" if envcfg.lang() == "zh" else "(untitled)")
                content = (str(item.get("content") or "")).strip()
                h = store._hash(project, title, content)
                exists = store._conn.execute(
                    "SELECT 1 FROM memories WHERE content_hash = ?", (h,)
                ).fetchone()
                if not exists:
                    would_create += 1
        return {
            "ok": True,
            "dryRun": True,
            "project": project,
            "sourceProject": source_project,
            "memoriesTotal": len(raw_memories),
            "wouldCreate": would_create,
            "wouldSkip": len(raw_memories) - would_create,
            "hasCheckpoint": cp_meta is not None,
            "hasHandoff": handoff_md is not None,
            "snapshots": len(raw_snaps),
        }

    ho_path = projects_mod.handoff_path(project)
    with projects_mod.handoff_lock(ho_path):
        cur_cp = store.get_checkpoint(project)
        cur_meta = cur_cp.meta if (cur_cp and isinstance(cur_cp.meta, dict)) else None
        cp_differs = cp_meta is not None and (cur_meta is None or not _checkpoint_semantic_equal(cur_meta, cp_meta))
        existing_md, existing_rev = projects_mod.read_handoff_md(ho_path)

        skip_handoff_write = False
        handoff_status: str | None = None
        if write_handoff and existing_md is not None:
            if handoff_md is not None:
                same_file = existing_md == handoff_md
            elif cp_meta is not None:
                same_file = cur_meta is not None and not cp_differs
            else:
                same_file = False
            if not same_file and not force and (expected_revision is None or expected_revision != existing_rev):
                existing_is_manual = (
                    existing_md.split("\n", 1)[0].strip() not in projects_mod.HANDOFF_MARKERS
                )
                if existing_is_manual:
                    skip_handoff_write = True
                    handoff_status = "manual"
                else:
                    zh = envcfg.lang() == "zh"
                    raise projects_mod.HandoffConflict(
                        f"目标项目「{project}」已存在不同的托管 HANDOFF.md（当前版本 {existing_rev}）。"
                        "为防止覆盖较新状态，请传 --force 或匹配的 expected_revision。"
                        if zh else
                        f"Target project '{project}' already has a different managed HANDOFF.md (current revision {existing_rev}). "
                        "Pass --force or a matching expected_revision to overwrite."
                    )
        elif (not write_handoff) and cur_cp is not None and cp_differs and not force:
            if expected_revision is None or expected_revision != existing_rev:
                zh = envcfg.lang() == "zh"
                raise projects_mod.HandoffConflict(
                    f"目标项目「{project}」已存在不同的活跃 checkpoint（当前看板版本 {existing_rev}）。"
                    "为防止无意覆盖较新状态，请传 --force 或匹配的 expected_revision。"
                    if zh else
                    f"Target project '{project}' already has a different active checkpoint (current revision {existing_rev}). "
                    "Pass --force or a matching expected_revision to overwrite."
                )

        created = 0
        skipped = 0
        for item in raw_memories:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "fact").strip() or "fact"
            title = str(item.get("title") or "")
            content = str(item.get("content") or "")
            status = str(item.get("status") or "active")
            if status not in ("active", "superseded"):
                status = "active"
            meta = item.get("meta") if isinstance(item.get("meta"), dict) else None
            source = str(item.get("source") or "bundle-import")
            ts = item.get("created_at") if isinstance(item.get("created_at"), str) else None
            sess_id = item.get("session_id") if isinstance(item.get("session_id"), str) else None
            mid, is_new = store.remember(
                project, kind, title, content,
                session_id=sess_id, status=status, ts=ts, meta=meta, source=source,
            )
            if is_new:
                created += 1
                if status == "active":
                    store.schedule_reembed(mid, title, content)
            else:
                skipped += 1

        checkpoint_imported = False
        handoff_written = False
        if skip_handoff_write:
            if cp_meta is not None and cp_differs:
                store.checkpoint_put(
                    project,
                    cp_meta,
                    source="bundle-import",
                    render_handoff=False,
                    reembed=True,
                    reset_fields=True,
                )
                checkpoint_imported = True
                _set_checkpoint_published_revision(store, project, None)
        elif write_handoff and handoff_md is not None:
            same_disk = existing_md == handoff_md
            written_rev = existing_rev if same_disk else None
            if (not same_disk) or cp_differs:
                st, _detail, new_rev = projects_mod.write_raw_handoff_md(project, handoff_md)
                handoff_written = st == "synced"
                if handoff_written:
                    written_rev = new_rev
            if cp_meta is not None:
                if cp_differs:
                    store.checkpoint_put(
                        project,
                        cp_meta,
                        source="bundle-import",
                        render_handoff=False,
                        reembed=True,
                        reset_fields=True,
                    )
                    checkpoint_imported = True
                if written_rev and _handoff_matches_checkpoint(project, handoff_md, cp_meta):
                    _set_checkpoint_published_revision(store, project, written_rev)
                else:
                    _set_checkpoint_published_revision(store, project, None)
            elif (handoff_written or same_disk) and cur_cp is not None:
                # Restoring a manual/free-form board with no checkpoint: retire stale active checkpoint.
                store._supersede_active_checkpoints(project, schema.now_iso())
        elif cp_meta is not None:
            need_handoff = bool(write_handoff and existing_md is None)
            if cp_differs or need_handoff:
                pub: dict[str, str] = {}
                store.checkpoint_put(
                    project,
                    cp_meta,
                    source="bundle-import",
                    render_handoff=bool(write_handoff),
                    reembed=cp_differs,
                    publication=pub,
                    reset_fields=True,
                    expected_revision=(existing_rev if write_handoff else None),
                    realign=bool(force),
                )
                checkpoint_imported = cp_differs
                handoff_written = bool(write_handoff and pub.get("status") == "synced")

        snapshots_imported = 0
        if raw_snaps:
            with store._lock:
                try:
                    for sr in raw_snaps:
                        if not isinstance(sr, dict) or not sr.get("revision"):
                            continue
                        detail_json = json.dumps(sr.get("detail") or {}, ensure_ascii=False)
                        cur = store._conn.execute(
                            """INSERT OR IGNORE INTO handoff_snapshots
                                 (project, revision, kind, worktree, branch, head_commit,
                                  dirty_digest, detail_json, actor, captured_at)
                               VALUES (?,?,?,?,?,?,?,?,?,?)""",
                            (
                                project,
                                str(sr["revision"]),
                                str(sr.get("kind") or "git"),
                                sr.get("worktree"),
                                sr.get("branch"),
                                sr.get("head_commit"),
                                sr.get("dirty_digest"),
                                detail_json,
                                str(sr.get("actor") or ""),
                                str(sr.get("captured_at") or schema.now_iso()),
                            ),
                        )
                        snapshots_imported += int(cur.rowcount or 0)
                    store._conn.commit()
                except Exception:
                    store._conn.rollback()
                    raise

    result: dict[str, Any] = {
        "ok": True,
        "dryRun": False,
        "project": project,
        "sourceProject": source_project,
        "created": created,
        "skipped": skipped,
        "checkpointImported": checkpoint_imported,
        "handoffWritten": handoff_written,
        "snapshotsImported": snapshots_imported,
    }
    if handoff_status is not None:
        result["handoffStatus"] = handoff_status
    return result


from backup_ops import _file_sha256, backup_workspace_data  # noqa: E402, F401
