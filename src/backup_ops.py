"""Verified local SQLite backup, optional off-repo mirror, and safe restore operations."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import projects as projects_mod
import schema


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_ro_uri(path: Path) -> str:
    """Build a SQLite read-only URI safe for Windows UNC paths and mapped drives."""
    uri = path.resolve().as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        # SQLite requires empty authority (four slashes) for UNC shares: file:////server/share/...
        uri = "file:////" + uri[len("file://"):]
    return uri + "?mode=ro"


def _assert_no_reparse_in_chain(path: Path) -> None:
    """Reject symlinks / junctions anywhere along the existing path prefix."""
    cur = path
    while True:
        if cur.exists() or cur.is_symlink():
            if cur.is_symlink():
                raise ValueError(f"Backup path contains a symlink: {cur}")
            if hasattr(cur, "is_junction") and cur.is_junction():
                raise ValueError(f"Backup path contains a junction: {cur}")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _prune_old_snapshots(root: Path, keep: int) -> int:
    """Rotate only complete wm-backup-* snapshots containing manifest.json."""
    if int(keep) <= 0 or not root.is_dir():
        return 0
    existing = sorted(
        (
            p for p in root.iterdir()
            if p.is_dir() and p.name.startswith("wm-backup-") and (p / "manifest.json").is_file()
        ),
        key=lambda p: p.name,
    )
    excess = len(existing) - int(keep)
    pruned = 0
    for old_dir in existing[:max(0, excess)]:
        shutil.rmtree(old_dir, ignore_errors=False)
        pruned += 1
    return pruned


def _copy_verified_mirror(
    snap_dir: Path,
    primary_root: Path,
    mirror_dir: str | Path,
    manifest: dict[str, Any],
    keep: int,
) -> tuple[str, int]:
    mirror_root = Path(mirror_dir)
    if mirror_root.resolve() == primary_root.resolve():
        raise ValueError("mirror_dir must be distinct from the primary backup directory.")
    _assert_no_reparse_in_chain(mirror_root)
    mirror_root.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse_in_chain(mirror_root)

    partial = mirror_root / f".partial-{uuid.uuid4().hex}"
    target = mirror_root / snap_dir.name
    try:
        partial.mkdir(parents=False, exist_ok=False)
        for entry in manifest.get("files") or []:
            name = str(entry["name"])
            src = snap_dir / name
            dst = partial / name
            shutil.copy2(src, dst)
            if dst.stat().st_size != int(entry["bytes"]) or _file_sha256(dst) != str(entry["sha256"]):
                raise RuntimeError(f"Mirror copy checksum mismatch for {name}")
        shutil.copy2(snap_dir / "manifest.json", partial / "manifest.json")
        if target.exists():
            raise FileExistsError(f"Mirror snapshot already exists: {target}")
        os.replace(partial, target)
    except Exception:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        raise
    pruned = _prune_old_snapshots(mirror_root, keep)
    return str(target), pruned


def backup_workspace_data(
    store: Any,
    dest_dir: str | Path | None = None,
    *,
    keep: int = 14,
    mirror_dir: str | Path | None = None,
    allow_mirror_failure: bool = False,
) -> dict[str, Any]:
    """Create a verified WAL-merged local backup of memory.db and project metadata atomically."""
    root = Path(dest_dir) if dest_dir is not None else (store.db_path.parent / "backup" / "snapshots")
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap_dir = root / f"wm-backup-{stamp}"
    seq = 1
    while snap_dir.exists():
        snap_dir = root / f"wm-backup-{stamp}-{seq}"
        seq += 1

    partial = root / f".partial-{uuid.uuid4().hex}"
    try:
        partial.mkdir(parents=False, exist_ok=False)
        snap_db = partial / "memory.db"
        src_conn = sqlite3.connect(str(store.db_path))
        dst_conn = sqlite3.connect(str(snap_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        chk_conn = sqlite3.connect(_sqlite_ro_uri(snap_db), uri=True)
        try:
            quick = str((chk_conn.execute("PRAGMA quick_check").fetchone() or [""])[0])
        finally:
            chk_conn.close()
        if quick.lower() != "ok":
            raise RuntimeError(f"Backup SQLite quick_check failed: {quick}")

        files: list[dict[str, Any]] = [{
            "name": snap_db.name,
            "bytes": snap_db.stat().st_size,
            "sha256": _file_sha256(snap_db),
        }]
        for extra in (projects_mod.REGISTRY_FILE, projects_mod.ALIAS_FILE):
            if extra.is_file() and not extra.is_symlink():
                dst = partial / extra.name
                shutil.copy2(extra, dst)
                files.append({
                    "name": dst.name,
                    "bytes": dst.stat().st_size,
                    "sha256": _file_sha256(dst),
                })

        manifest = {
            "created_at": schema.now_iso(),
            "store_id": store.store_id(),
            "stats": store.stats(),
            "quick_check": quick,
            "files": files,
        }
        _atomic_write_json(partial / "manifest.json", manifest)
        os.replace(partial, snap_dir)
    except Exception:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        raise

    pruned = _prune_old_snapshots(root, keep)
    result: dict[str, Any] = {
        "ok": True,
        "primaryOk": True,
        "path": str(snap_dir),
        "files": [f["name"] for f in files],
        "quickCheck": quick,
        "pruned": pruned,
    }
    if mirror_dir is not None and str(mirror_dir).strip():
        try:
            mirror_path, mirror_pruned = _copy_verified_mirror(snap_dir, root, mirror_dir, manifest, keep)
            result["mirrorOk"] = True
            result["mirrorPath"] = mirror_path
            result["mirrorPruned"] = mirror_pruned
        except Exception as exc:  # noqa: BLE001
            if not allow_mirror_failure:
                raise
            result["ok"] = False
            result["mirrorOk"] = False
            result["mirrorError"] = str(exc)
    return result


def verify_backup_snapshot(snapshot_dir: str | Path) -> dict[str, Any]:
    """Verify manifest.json file sizes, SHA-256 checksums, reparse safety, and SQLite quick_check."""
    snap = Path(snapshot_dir)
    errors: list[str] = []
    if not snap.is_dir():
        return {"ok": False, "path": str(snap), "errors": [f"Snapshot directory not found: {snap}"]}
    try:
        _assert_no_reparse_in_chain(snap)
    except ValueError as exc:
        return {"ok": False, "path": str(snap), "errors": [str(exc)]}
    manifest_path = snap / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return {"ok": False, "path": str(snap), "errors": [f"Missing manifest.json in {snap}"]}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "path": str(snap), "errors": [f"Invalid manifest.json: {exc}"]}

    raw_files = manifest.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        return {"ok": False, "path": str(snap), "errors": ["manifest.json lists no files"]}

    verified_files: list[str] = []
    has_db = False
    for entry in raw_files:
        if not isinstance(entry, dict) or not entry.get("name"):
            errors.append("Invalid file entry in manifest.json")
            continue
        name = str(entry["name"])
        if "/" in name or "\\" in name or name in (".", ".."):
            errors.append(f"Unsafe file name in manifest.json: {name}")
            continue
        fpath = snap / name
        if not fpath.is_file() or fpath.is_symlink():
            errors.append(f"Missing or symlinked snapshot file: {name}")
            continue
        if hasattr(fpath, "is_junction") and fpath.is_junction():
            errors.append(f"Junction snapshot file rejected: {name}")
            continue
        actual_bytes = fpath.stat().st_size
        exp_bytes = entry.get("bytes")
        if exp_bytes is not None and actual_bytes != int(exp_bytes):
            errors.append(f"Size mismatch for {name}: expected {exp_bytes}, got {actual_bytes}")
            continue
        exp_sha = str(entry.get("sha256") or "")
        actual_sha = _file_sha256(fpath)
        if not exp_sha or actual_sha != exp_sha:
            errors.append(f"SHA-256 mismatch for {name}")
            continue
        verified_files.append(name)
        if name == "memory.db":
            has_db = True

    quick = ""
    if not has_db:
        errors.append("Snapshot is missing memory.db")
    elif not errors:
        db_path = snap / "memory.db"
        try:
            chk_conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True)
            try:
                quick = str((chk_conn.execute("PRAGMA quick_check").fetchone() or [""])[0])
            finally:
                chk_conn.close()
            if quick.lower() != "ok":
                errors.append(f"SQLite quick_check failed: {quick}")
        except sqlite3.Error as exc:
            errors.append(f"SQLite verification error: {exc}")

    return {
        "ok": not errors,
        "path": str(snap),
        "storeId": manifest.get("store_id"),
        "createdAt": manifest.get("created_at"),
        "files": verified_files,
        "quickCheck": quick,
        "errors": errors,
    }


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _raw_pre_restore_backup(db_path: Path, keep: int = 5) -> str:
    """Copy existing DB/WAL/SHM and metadata raw without opening or quick-checking a damaged DB."""
    root = db_path.parent / "backup" / "pre-restore"
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = root / f"wm-backup-{stamp}"
    seq = 1
    while dest.exists():
        dest = root / f"wm-backup-{stamp}-{seq}"
        seq += 1
    partial = root / f".partial-{uuid.uuid4().hex}"
    copied: list[str] = []
    try:
        partial.mkdir(parents=False, exist_ok=False)
        for src in (
            db_path,
            Path(str(db_path) + "-wal"),
            Path(str(db_path) + "-shm"),
            projects_mod.REGISTRY_FILE,
            projects_mod.ALIAS_FILE,
        ):
            if src.is_file() and not src.is_symlink():
                shutil.copy2(src, partial / src.name)
                copied.append(src.name)
        _atomic_write_json(partial / "manifest.json", {
            "created_at": schema.now_iso(),
            "kind": "pre-restore-raw",
            "files": copied,
        })
        os.replace(partial, dest)
    except Exception:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        raise
    _prune_old_snapshots(root, keep)
    return str(dest)


def restore_workspace_backup(
    target: Any,
    snapshot_dir: str | Path,
    *,
    verify_only: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Verify a backup snapshot and optionally restore it (works even when the live DB is corrupt)."""
    check = verify_backup_snapshot(snapshot_dir)
    if not check["ok"]:
        raise ValueError("Backup verification failed: " + "; ".join(check["errors"]))
    snap = Path(snapshot_dir)
    if verify_only or dry_run:
        return {
            "ok": True,
            "verified": True,
            "applied": False,
            "dryRun": bool(dry_run),
            "verifyOnly": bool(verify_only),
            "path": str(snap),
            "storeId": check.get("storeId"),
            "createdAt": check.get("createdAt"),
            "files": check["files"],
            "quickCheck": check["quickCheck"],
        }

    is_store = hasattr(target, "db_path") and hasattr(target, "_lock")
    db_path = Path(target.db_path) if is_store else Path(target)
    pre_path = _raw_pre_restore_backup(db_path, keep=5)
    snap_db = snap / "memory.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    replaced_raw = False

    def _apply_db() -> str:
        nonlocal replaced_raw
        try:
            src_conn = sqlite3.connect(_sqlite_ro_uri(snap_db), uri=True)
            dst_conn = sqlite3.connect(str(db_path))
            try:
                src_conn.backup(dst_conn)
                q = str((dst_conn.execute("PRAGMA quick_check").fetchone() or [""])[0])
                if q.lower() != "ok":
                    raise RuntimeError(f"Post-restore SQLite quick_check failed: {q}")
                return q
            finally:
                dst_conn.close()
                src_conn.close()
        except sqlite3.DatabaseError:
            # Target DB header or schema is unreadable: replace files atomically after closing connections.
            if is_store:
                try:
                    target.close()
                except Exception:  # noqa: BLE001
                    pass
            for sidecar in (Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
                if sidecar.exists():
                    sidecar.unlink()
            _atomic_copy_file(snap_db, db_path)
            replaced_raw = True
            chk = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True)
            try:
                q = str((chk.execute("PRAGMA quick_check").fetchone() or [""])[0])
            finally:
                chk.close()
            if q.lower() != "ok":
                raise RuntimeError(f"Post-restore SQLite quick_check failed: {q}")
            return q

    if is_store:
        with target._lock:
            quick = _apply_db()
    else:
        quick = _apply_db()

    verified_set = set(check["files"])
    restored_meta: list[str] = []
    removed_meta: list[str] = []
    for meta_file in (projects_mod.REGISTRY_FILE, projects_mod.ALIAS_FILE):
        if meta_file.name in verified_set:
            candidate = snap / meta_file.name
            _atomic_copy_file(candidate, meta_file)
            restored_meta.append(meta_file.name)
        elif meta_file.is_file() and not meta_file.is_symlink():
            meta_file.unlink()
            removed_meta.append(meta_file.name)

    projects_mod._CACHE["at"] = 0.0
    projects_mod._CACHE["dirs"] = []
    if is_store and not replaced_raw:
        target._invalidate_vec_cache()
    return {
        "ok": True,
        "verified": True,
        "applied": True,
        "replacedRaw": replaced_raw,
        "path": str(snap),
        "preRestoreBackup": pre_path,
        "files": ["memory.db", *restored_meta],
        "removedMeta": removed_meta,
        "quickCheck": quick,
    }
