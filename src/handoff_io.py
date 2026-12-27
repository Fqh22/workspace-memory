"""HANDOFF.md markers, locking, conflict types, atomic writes, and format parsing."""
from __future__ import annotations

import hashlib
import os
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import local
from typing import Any

import envcfg
import paths
from filelock import FileLock

HANDOFF_MARKER = "<!-- workspace-memory: shared-handoff -->"
FILE_ONLY_MARKER = "<!-- workspace-memory: file-only -->"
CHECKPOINT_MARKER = "<!-- workspace-memory: checkpoint -->"
CHECKPOINT_CARD_SEPARATOR = "\n\n---\n<!-- workspace-memory: checkpoint card -->\n\n"
LEGACY_HANDOFF_MARKER = "<!-- dsh-rag: shared-handoff -->"
LEGACY_FILE_ONLY_MARKER = "<!-- dsh-rag: file-only -->"
LEGACY_CHECKPOINT_MARKER = "<!-- dsh-rag: checkpoint -->"
LEGACY_CHECKPOINT_CARD_SEPARATOR = "\n\n---\n<!-- dsh-rag: checkpoint card -->\n\n"
HANDOFF_MARKERS = (HANDOFF_MARKER, LEGACY_HANDOFF_MARKER)
FILE_ONLY_MARKERS = (FILE_ONLY_MARKER, LEGACY_FILE_ONLY_MARKER)
CHECKPOINT_MARKERS = (CHECKPOINT_MARKER, LEGACY_CHECKPOINT_MARKER)
CHECKPOINT_BASELINE_HEADER = "## Baseline (stable)\n"
LEGACY_CHECKPOINT_BASELINE_HEADER = "## 基线（稳定）\n"
CHECKPOINT_BASELINE_HEADERS = (CHECKPOINT_BASELINE_HEADER, LEGACY_CHECKPOINT_BASELINE_HEADER)
UPDATED_PREFIXES = ("Updated: ", "更新时间：")
_LEGACY_STORE_NOTE = "> 由本地记忆服务（MCP）自动同步，数据源：`dsh-rag/data/memory.db`"
MISSING_REVISION = "missing"
_HELD_HANDOFF_LOCK = local()


def checkpoint_baseline_header() -> str:
    return LEGACY_CHECKPOINT_BASELINE_HEADER if envcfg.lang() == "zh" else CHECKPOINT_BASELINE_HEADER


class HandoffConflict(ValueError):
    """The caller needs to read the current handoff before replacing it."""

    def __init__(
        self,
        message: str,
        *,
        conflicts: list[str] | None = None,
        diffs: dict[str, Any] | None = None,
        code: str = "",
    ) -> None:
        super().__init__(message)
        self.conflicts = list(conflicts) if conflicts else []
        self.diffs = dict(diffs) if diffs else {}
        self.code = code


def _replace_with_retry(src: Path, dst: Path) -> None:
    """Replace dst with src, retrying briefly on transient file/reader locks."""
    delays = (0.02, 0.05, 0.1)
    for attempt in range(len(delays) + 1):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt >= len(delays):
                raise
            time.sleep(delays[attempt])


def read_handoff_md(path: Path) -> tuple[str | None, str]:
    """Read the published file and derive a revision from the same snapshot."""
    if path.is_symlink():
        raise OSError(f"交接看板是符号链接：{path}")
    delays = (0.02, 0.05, 0.1)
    for attempt in range(len(delays) + 1):
        try:
            data = path.read_bytes()
            return data.decode("utf-8-sig"), hashlib.sha256(data).hexdigest()
        except FileNotFoundError:
            return None, MISSING_REVISION
        except PermissionError:
            if attempt >= len(delays):
                raise
            time.sleep(delays[attempt])
    raise PermissionError(str(path))


def handoff_write_status(
    text: str | None, revision: str, expected_revision: str | None, *, require_revision: bool,
) -> str | None:
    if text is not None and text.split("\n", 1)[0].strip() not in HANDOFF_MARKERS:
        return "manual"
    if expected_revision is not None and expected_revision != revision:
        return "conflict"
    second_line = text.splitlines()[1].strip() if text is not None and len(text.splitlines()) > 1 else ""
    if expected_revision is None and text is not None and (
        require_revision or second_line in FILE_ONLY_MARKERS
    ):
        return "conflict"
    return None


def is_file_only_handoff(text: str | None) -> bool:
    if text is None:
        return False
    lines = text.splitlines()
    if not lines or lines[0].strip() not in HANDOFF_MARKERS:
        return False
    if len(lines) > 1 and lines[1].strip() in CHECKPOINT_MARKERS:
        return False
    return _LEGACY_STORE_NOTE not in lines[:7]


def is_managed_checkpoint_handoff(text: str | None) -> bool:
    """Return True when text carries managed checkpoint markers (not manual or file-only)."""
    if text is None:
        return False
    lines = text.splitlines()
    if not lines or lines[0].strip() not in HANDOFF_MARKERS:
        return False
    return not is_file_only_handoff(text)


def checkpoint_handoff_parts(text: str) -> tuple[str, str] | None:
    """Read the baseline and card from a published checkpoint snapshot (new or legacy markers)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() not in HANDOFF_MARKERS:
        return None
    is_new_cp = len(lines) >= 7 and lines[1].strip() in CHECKPOINT_MARKERS
    is_legacy_cp = (not is_new_cp) and (_LEGACY_STORE_NOTE in lines[:7])
    if is_new_cp:
        if not any(lines[4].startswith(prefix) for prefix in UPDATED_PREFIXES) or lines[5]:
            return None
        body = "\n".join(lines[6:]).strip()
    elif is_legacy_cp:
        start_idx = next(
            (i + 1 for i, ln in enumerate(lines[:10]) if any(ln.startswith(p) for p in UPDATED_PREFIXES)),
            None,
        )
        if start_idx is None:
            note_idx = next(i for i, ln in enumerate(lines[:7]) if ln == _LEGACY_STORE_NOTE)
            start_idx = note_idx + 1
        while start_idx < len(lines) and not lines[start_idx].strip():
            start_idx += 1
        body = "\n".join(lines[start_idx:]).strip()
    else:
        return None

    for base_hdr in CHECKPOINT_BASELINE_HEADERS:
        if body.startswith(base_hdr):
            for sep in (CHECKPOINT_CARD_SEPARATOR, LEGACY_CHECKPOINT_CARD_SEPARATOR, "\n\n---\n\n"):
                if sep in body and body.count(sep) == 1:
                    baseline, card = body[len(base_hdr):].split(sep, 1)
                    return baseline, card
            # Never silently merge a baseline section into the card body when separators are damaged.
            return None
    return "", body


@contextmanager
def handoff_lock(path: Path):
    """Cross-process file lock keyed by canonical handoff path (re-entrant per thread)."""
    key = hashlib.sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()
    held = getattr(_HELD_HANDOFF_LOCK, "keys", None)
    if held is None:
        held = _HELD_HANDOFF_LOCK.keys = set()
    if key in held:
        yield
        return
    directory = paths.DATA_ROOT / "handoff-locks"
    directory.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(directory / key), timeout=15)
    with lock:
        held.add(key)
        try:
            yield
        finally:
            held.remove(key)


def restore_raw_bytes(path: Path, previous_bytes: bytes | None) -> None:
    """Best-effort rollback of a handoff file inside an already-held handoff_lock."""
    if previous_bytes is None:
        with suppress(OSError):
            path.unlink(missing_ok=True)
        return
    staged: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            dir=path.parent, prefix=".handoff-rb-", suffix=".tmp", mode="wb", delete=False,
        ) as tmp:
            staged = Path(tmp.name)
            tmp.write(previous_bytes)
        _replace_with_retry(staged, path)
    finally:
        if staged is not None:
            with suppress(OSError):
                staged.unlink(missing_ok=True)


def write_handoff_to_path(
    path: Path, name: str, content: str, updated_at: str, *, expected_revision: str | None = None,
    file_only: bool = False, checkpoint: bool = False, require_revision: bool = False,
) -> tuple[str, str]:
    """Publish a managed card to an explicit path. Compare and replace under handoff_lock."""
    marker = f"{HANDOFF_MARKER}\n"
    if checkpoint:
        marker += f"{CHECKPOINT_MARKER}\n"
    elif file_only:
        marker += f"{FILE_ONLY_MARKER}\n"
    if envcfg.lang() == "zh":
        heading = f"# {name} · 共享交接\n\n更新时间：{updated_at}\n\n"
    else:
        heading = f"# {name} · Shared Handoff\n\nUpdated: {updated_at}\n\n"
    body = marker + heading + f"{content.strip()}\n"
    staged = None
    try:
        with handoff_lock(path):
            text, revision = read_handoff_md(path)
            status = handoff_write_status(text, revision, expected_revision, require_revision=require_revision)
            if status:
                return status, str(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                dir=path.parent, prefix=".handoff-", suffix=".tmp", mode="w",
                encoding="utf-8", newline="\n", delete=False,
            ) as tmp:
                staged = Path(tmp.name)
                tmp.write(body)
            _replace_with_retry(staged, path)
        return "synced", str(path)
    except (OSError, UnicodeError, RuntimeError) as exc:
        return "failed", f"{path}: {exc}"
    finally:
        if staged is not None:
            with suppress(OSError):
                staged.unlink(missing_ok=True)


def write_raw_handoff_to_path(path: Path, raw_content: str) -> tuple[str, str, str]:
    """Write HANDOFF.md verbatim (no added headers/markers/timestamps) under handoff_lock."""
    data = raw_content.encode("utf-8")
    new_rev = hashlib.sha256(data).hexdigest()
    staged = None
    try:
        with handoff_lock(path):
            if path.is_symlink():
                return "failed", f"{path}: symlink refused", ""
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                dir=path.parent, prefix=".handoff-", suffix=".tmp",
                mode="wb", delete=False,
            ) as tmp:
                staged = Path(tmp.name)
                tmp.write(data)
            _replace_with_retry(staged, path)
        return "synced", str(path), new_rev
    except (OSError, UnicodeError, RuntimeError) as exc:
        return "failed", f"{path}: {exc}", ""
    finally:
        if staged is not None:
            with suppress(OSError):
                staged.unlink(missing_ok=True)
