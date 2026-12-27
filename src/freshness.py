"""工作区现场指纹采集与交接新鲜度三态评估（fresh / stale / unknown）。

原则：
- 绝不给假绿灯：缺少快照、worktree 历史分叉、非 Git 弱信号变动或 git 超时，统一返回 unknown；
- 绝不自触发：排除 HANDOFF.md 自身及临时发布锁文件；
- 严格限重：所有 git 命令硬超时 2 秒；尾部渲染正常仅 1 行，异常最多列 5 条改动与 3 条打卡。
"""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import envcfg

GIT_TIMEOUT_SEC = 2.0
MAX_ITEMS = 5
MAX_HASH_FILES = 25
MAX_STAT_FILES = 500
MAX_STORED_DIRTY_FILES = 40
MAX_HASH_BYTES = 512 * 1024
FS_SCAN_LIMIT = 200
_IGNORE_NAMES = {".git", "__pycache__", "node_modules", ".venv"}


def tracked_files_from_cp(cp_meta: dict[str, Any] | None) -> list[str]:
    if not isinstance(cp_meta, dict):
        return []
    out: list[str] = []
    for item in (cp_meta.get("files") or []):
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
            out.append(item["path"].strip())
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _norm_path(p: Path | str) -> str:
    try:
        return os.path.normcase(str(Path(p).resolve()))
    except (OSError, RuntimeError):
        return os.path.normcase(str(p))


def _is_ignored_rel(rel: str, handoff_rel: str) -> bool:
    norm = rel.replace("\\", "/").removeprefix("./")
    hnorm = handoff_rel.replace("\\", "/").removeprefix("./")
    if norm.lower() == hnorm.lower():
        return True
    name = norm.rsplit("/", 1)[-1]
    if name.startswith(".handoff-") and name.endswith(".tmp"):
        return True
    if name.endswith(".pyc"):
        return True
    parts = set(norm.split("/"))
    return bool(parts & _IGNORE_NAMES)


def _git(cwd: Path, *args: str, strip: bool = True) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SEC,
        )
        out = proc.stdout or ""
        return proc.returncode, (out.strip() if strip else out.rstrip("\r\n"))
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def _dirty_signature(path: Path, *, content: bool) -> str:
    """Preserve snapshot signatures, including links, without repeated stat calls."""
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()[:12]
        if not stat.S_ISREG(st.st_mode):
            return "missing"
        if not content:
            return f"st:{st.st_size}:{int(st.st_mtime_ns)}"
        if st.st_size > MAX_HASH_BYTES:
            return f"sz:{st.st_size}:{int(st.st_mtime_ns)}"
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "err"


def _git_dirty_entries(
    repo_root: Path, handoff_rel: str, scope_prefix: str = "",
) -> tuple[list[tuple[str, str]], bool]:
    """返回 ([(status_code, rel_path), ...], ok)。排除 HANDOFF.md 自身并可选限域到子目录。"""
    args = ["status", "--porcelain=v1", "-z", "-uall"]
    if scope_prefix:
        args.extend(["--", scope_prefix])
    rc, out = _git(repo_root, *args, strip=False)
    if rc != 0 or "\ufffd" in out:
        return [], False
    entries: list[tuple[str, str]] = []
    # -z returns literal names (including whitespace and non-ASCII bytes).
    # A rename/copy has its destination first, then a separate source field.
    fields = iter(out.split("\0"))
    for raw in fields:
        if len(raw) < 4:
            continue
        code = raw[:2]
        path_part = raw[3:]
        if "R" in code or "C" in code:
            source = next(fields, "")
            if not source:
                return [], False
            if "R" in code and not _is_ignored_rel(source, handoff_rel):
                entries.append(("D ", source))
        if _is_ignored_rel(path_part, handoff_rel):
            continue
        entries.append((code, path_part.replace("\\", "/")))
    entries.sort(key=lambda x: (x[1], x[0]))
    return entries, True


def _dirty_digest(
    repo_root: Path, entries: list[tuple[str, str]], tracked_files: list[str] | None,
) -> tuple[str, dict[str, str], bool]:
    if not entries:
        return "", {}, False
    tracked_set = {f.replace("\\", "/").removeprefix("./") for f in (tracked_files or []) if f}
    h = hashlib.sha256()
    file_hashes: dict[str, str] = {}
    # Sampling priority must not affect the order of the digest.
    ordered = sorted(entries, key=lambda x: (0 if x[1] in tracked_set else 1, x[1]))
    for i, (_, rel) in enumerate(ordered[:MAX_STAT_FILES]):
        file_hashes[rel] = _dirty_signature(repo_root / rel, content=i < MAX_HASH_FILES)
    for code, rel in entries:  # _git_dirty_entries already orders by path and status
        fhash = file_hashes.get(rel, "")
        h.update(f"{code}|{rel}|{fhash}\n".encode("utf-8"))
    partial = len(entries) > MAX_STAT_FILES or "err" in file_hashes.values()
    return h.hexdigest()[:16], file_hashes, partial


def _fs_fingerprint(
    target_dir: Path,
    handoff_rel: str,
    tracked_files: list[str] | None = None,
) -> tuple[str, list[tuple[str, int]], bool, int]:
    """非 Git 目录的文件摘要：优先全深度核对 tracked_files，再扫两层目录（最多 FS_SCAN_LIMIT 个）。"""
    items_map: dict[str, tuple[int, int]] = {}
    root_res = target_dir.resolve()
    tracked_checked = 0
    truncated = False

    for raw in tracked_files or []:
        rel = str(raw or "").strip().replace("\\", "/").removeprefix("./")
        if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            continue
        if _is_ignored_rel(rel, handoff_rel):
            continue
        cand = target_dir / rel
        tracked_checked += 1
        try:
            if cand.is_symlink():
                if not cand.resolve().is_relative_to(root_res):
                    continue
            if cand.is_file():
                st = cand.stat()
                items_map[rel] = (int(st.st_size), int(st.st_mtime_ns))
            else:
                items_map[rel] = (-1, 0)
        except OSError:
            items_map[rel] = (-1, 0)

    try:
        for p in sorted(target_dir.iterdir()):
            if p.name in _IGNORE_NAMES or p.name.startswith("."):
                continue
            rel = p.name
            if p.is_file():
                if _is_ignored_rel(rel, handoff_rel):
                    continue
                if rel not in items_map:
                    try:
                        st = p.stat()
                        items_map[rel] = (int(st.st_size), int(st.st_mtime_ns))
                    except OSError:
                        continue
            elif p.is_dir():
                try:
                    for sub in sorted(p.iterdir()):
                        if sub.name in _IGNORE_NAMES or sub.name.startswith("."):
                            continue
                        if sub.is_dir():
                            truncated = True
                            continue
                        if not sub.is_file():
                            continue
                        sub_rel = f"{rel}/{sub.name}"
                        if _is_ignored_rel(sub_rel, handoff_rel):
                            continue
                        if sub_rel not in items_map:
                            try:
                                st = sub.stat()
                                items_map[sub_rel] = (int(st.st_size), int(st.st_mtime_ns))
                            except OSError:
                                continue
                        if len(items_map) >= FS_SCAN_LIMIT:
                            truncated = True
                            break
                except OSError:
                    truncated = True
                    continue
            if len(items_map) >= FS_SCAN_LIMIT:
                truncated = True
                break
    except OSError:
        return "", [], True, tracked_checked

    h = hashlib.sha256()
    for rel in sorted(items_map):
        sz, mt = items_map[rel]
        h.update(f"{rel}|{sz}|{mt}\n".encode("utf-8"))
    recent = sorted([(rel, mt) for rel, (_, mt) in items_map.items() if mt > 0], key=lambda x: x[1], reverse=True)
    return h.hexdigest()[:16], recent, truncated, tracked_checked


def capture_snapshot(
    target_dir: Path,
    *,
    tracked_files: list[str] | None = None,
    actor: str = "",
    handoff_rel: str = "HANDOFF.md",
) -> dict[str, Any]:
    """采集目录当前现场快照（Git 优先，非 Git 退回弱文件系统摘要）。"""
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    resolved = target_dir.resolve()
    # One rev-parse for root, commit and branch. Split from the right so a newline
    # in a directory name cannot shift the commit or branch fields.
    rc, refs = _git(resolved, "rev-parse", "--show-toplevel", "HEAD", "--abbrev-ref", "HEAD", strip=False)
    fields = refs.rsplit("\n", 2)
    if rc == 0 and len(fields) == 3 and fields[0]:
        top, head, branch = fields
        repo_root = Path(top).resolve()
        try:
            sub_prefix = resolved.relative_to(repo_root).as_posix()
        except ValueError:
            sub_prefix = ""
        if sub_prefix == ".":
            sub_prefix = ""
        eff_handoff_rel = f"{sub_prefix}/{handoff_rel}" if (sub_prefix and handoff_rel == "HANDOFF.md") else handoff_rel
        entries, ok_status = _git_dirty_entries(repo_root, eff_handoff_rel, scope_prefix=sub_prefix)
        if head and ok_status:
            digest, file_hashes, partial = _dirty_digest(repo_root, entries, tracked_files)
            tracked_set = {f.replace("\\", "/").removeprefix("./") for f in (tracked_files or []) if f}
            prioritized = sorted(entries, key=lambda x: (0 if x[1] in tracked_set else 1, x[1]))
            stored_dirty = [rel for _, rel in prioritized[:MAX_STORED_DIRTY_FILES]]
            stored_set = set(stored_dirty) | tracked_set
            stored_hashes = {k: v for k, v in file_hashes.items() if k in stored_set}
            return {
                "kind": "git",
                "worktree": str(repo_root),
                "scope": sub_prefix,
                "branch": branch or "HEAD",
                "head_commit": head,
                "dirty_digest": digest,
                "dirty_files": stored_dirty,
                "dirty_files_total": len(entries),
                "file_hashes": stored_hashes,
                "partial": partial,
                "actor": actor,
                "captured_at": ts,
            }

    fs_dig, recent, truncated, tracked_checked = _fs_fingerprint(
        resolved, handoff_rel, tracked_files=tracked_files,
    )
    clean_tracked = sorted({
        str(f).strip().replace("\\", "/").removeprefix("./")
        for f in (tracked_files or [])
        if str(f).strip()
    })
    return {
        "kind": "fs",
        "worktree": str(resolved),
        "branch": "",
        "head_commit": "",
        "dirty_digest": fs_dig,
        "recent_files": [r for r, _ in recent[:MAX_ITEMS]],
        "partial": truncated,
        "tracked_checked": tracked_checked,
        "tracked_files": clean_tracked,
        "actor": actor,
        "captured_at": ts,
    }


def _msg(en: str, zh: str) -> str:
    return zh if envcfg.lang() == "zh" else en


def evaluate_freshness(
    saved: dict[str, Any] | None,
    current_dir: Path | None,
    *,
    handoff_rel: str = "HANDOFF.md",
    tracked_files: list[str] | None = None,
) -> dict[str, Any]:
    """比对已保存的发布快照与当前工作区，返回三态结果（fresh / stale / unknown）。"""
    base = {
        "state": "unknown",
        "reason": "",
        "commits_behind": 0,
        "commit_subjects": [],
        "changed_files": [],
        "changed_total": 0,
        "worktree": str(current_dir) if current_dir else "",
        "branch": "",
        "head_short": "",
    }
    if not saved:
        base["reason"] = _msg(
            "no snapshot for current handoff revision (legacy or manually edited)",
            "当前交接版本缺少对应的现场快照（老版本或人工编辑过看板）",
        )
        return base
    if not current_dir or not current_dir.is_dir():
        base["reason"] = _msg("project directory missing or inaccessible", "项目目录不存在或不可访问")
        return base

    cur = capture_snapshot(current_dir, tracked_files=tracked_files, handoff_rel=handoff_rel)
    base["worktree"] = cur.get("worktree", "")
    base["branch"] = cur.get("branch", "")
    if cur.get("head_commit"):
        base["head_short"] = cur["head_commit"][:7]

    if saved.get("kind") != cur.get("kind"):
        base["reason"] = _msg("workspace type changed (Git vs non-Git)", "现场类型不一致（Git / 非 Git）")
        return base

    if cur["kind"] == "fs":
        partial = bool(cur.get("partial") or saved.get("partial"))
        base["partial"] = partial
        if saved.get("dirty_digest") == cur.get("dirty_digest"):
            base["state"] = "fresh"
            if partial:
                base["reason"] = _msg(
                    "non-Git directory unchanged within checked scope (2 levels + tracked files)",
                    "非 Git 目录已检查范围未变（两层目录与关键文件）",
                )
            else:
                base["reason"] = _msg("non-Git directory digest unchanged", "非 Git 目录摘要未变")
            return base
        base["state"] = "unknown"
        base["reason"] = _msg(
            "files changed in non-Git directory (weak signal; verify latest outputs)",
            "非 Git 目录文件有变动（弱信号，建议核对最新产物）",
        )
        tracked_set = {f.replace("\\", "/").removeprefix("./") for f in (tracked_files or []) if f}
        ranked = sorted(
            list(cur.get("recent_files") or []),
            key=lambda r: (0 if r in tracked_set else 1),
        )
        base["changed_files"] = ranked[:MAX_ITEMS]
        base["changed_total"] = len(base["changed_files"])
        return base

    # Git 场景
    repo_root = Path(cur["worktree"])
    saved_head = str(saved.get("head_commit") or "")
    cur_head = str(cur.get("head_commit") or "")
    same_wt = _norm_path(saved.get("worktree") or "") == _norm_path(cur.get("worktree") or "")
    saved_dirty = str(saved.get("dirty_digest") or "")
    cur_dirty = str(cur.get("dirty_digest") or "")

    tracked_set = {f.replace("\\", "/").removeprefix("./") for f in (tracked_files or []) if f}

    def _diff_dirty_files() -> list[str]:
        old_hashes = saved.get("file_hashes") or {}
        new_hashes = cur.get("file_hashes") or {}
        old_set = set(saved.get("dirty_files") or [])
        new_set = set(cur.get("dirty_files") or [])
        changed: set[str] = (new_set - old_set) | (old_set - new_set)
        for rel in new_set & old_set:
            if new_hashes.get(rel) != old_hashes.get(rel):
                changed.add(rel)
        return sorted(changed, key=lambda r: (0 if r in tracked_set else 1, r))

    if saved_head == cur_head:
        if same_wt:
            if saved_dirty == cur_dirty:
                if cur.get("partial") or saved.get("partial"):
                    base["reason"] = _msg(
                        f"cannot verify all dirty files (checked up to {MAX_STAT_FILES}); inspect git diff",
                        f"无法完整核对未提交文件（最多校验 {MAX_STAT_FILES} 个文件），请检查 git diff",
                    )
                    return base
                base["state"] = "fresh"
                base["reason"] = _msg("matches handoff snapshot", "与交接快照一致")
                return base
            changed = _diff_dirty_files()
            base["state"] = "stale"
            integrations = {".agents/hooks.json", ".agents/mcp_config.json", ".mcp.json",
                            ".claude/settings.local.json", ".codex/config.toml", ".codex/hooks.json",
                            ".cursor/mcp.json", ".vscode/mcp.json"}
            if changed and set(changed) <= integrations:
                base["reason"] = _msg("client configuration changed", "客户端配置文件有变化")
                base["reason_code"] = "client_config"
            else:
                base["reason"] = _msg("working tree changed after handoff", "交接后工作区存在新改动")
            base["changed_files"] = changed[:MAX_ITEMS]
            base["changed_total"] = len(changed) or max(
                1, abs(int(cur.get("dirty_files_total") or 0) - int(saved.get("dirty_files_total") or 0))
            )
            return base
        if not saved_dirty and not cur_dirty:
            base["state"] = "fresh"
            base["reason"] = _msg("different worktree at same clean commit", "跨工作树但同处干净提交")
            return base
        base["state"] = "unknown"
        base["reason"] = _msg(
            "different worktree with uncommitted changes; cannot compare directly",
            "当前工作树与上次交接工作树不同且存在未提交改动，无法直接比对",
        )
        return base

    rc_anc, _ = _git(repo_root, "merge-base", "--is-ancestor", saved_head, cur_head)
    if rc_anc == 0:
        cur_scope = str(cur.get("scope") or "")
        saved_scope = str(saved.get("scope") or "")
        scope_args = ["--", cur_scope] if (cur_scope and cur_scope == saved_scope) else []
        rc_cnt, cnt_s = _git(repo_root, "rev-list", "--count", f"{saved_head}..{cur_head}", *scope_args)
        commits_behind = int(cnt_s) if rc_cnt == 0 and cnt_s.isdigit() else 1
        if commits_behind == 0 and scope_args:
            if same_wt and saved_dirty == cur_dirty:
                if cur.get("partial") or saved.get("partial"):
                    base["reason"] = _msg(
                        f"cannot verify all dirty files (checked up to {MAX_STAT_FILES}); inspect git diff",
                        f"无法完整核对未提交文件（最多校验 {MAX_STAT_FILES} 个文件），请检查 git diff",
                    )
                    return base
                base["state"] = "fresh"
                base["reason"] = _msg("matches handoff snapshot within subdirectory", "子目录与交接快照一致")
                return base
            changed = _diff_dirty_files() if same_wt else list(cur.get("dirty_files") or [])
            base["state"] = "stale"
            base["reason"] = _msg("working tree changed after handoff", "交接后工作区存在新改动")
            base["changed_files"] = changed[:MAX_ITEMS]
            base["changed_total"] = len(changed) or 1
            return base
        rc_log, log_out = _git(repo_root, "log", "--format=%s", f"-n{MAX_ITEMS}", f"{saved_head}..{cur_head}", *scope_args)
        subjects = [line.strip() for line in log_out.splitlines() if line.strip()] if rc_log == 0 else []
        changed = _diff_dirty_files() if same_wt else list(cur.get("dirty_files") or [])
        base["state"] = "stale"
        base["reason"] = _msg(
            f"handoff is {commits_behind} commit(s) behind",
            f"交接落后 {commits_behind} 个提交",
        )
        base["commits_behind"] = commits_behind
        base["commit_subjects"] = subjects[:MAX_ITEMS]
        base["changed_files"] = changed[:MAX_ITEMS]
        base["changed_total"] = len(changed)
        return base

    base["state"] = "unknown"
    if not same_wt:
        base["reason"] = _msg(
            f"separate worktree ({cur.get('branch') or 'HEAD'}) diverged from handoff branch",
            f"当前位于独立工作树（{cur.get('branch') or 'HEAD'}），与上次交接分支历史分叉，无法直接比对",
        )
    else:
        base["reason"] = _msg(
            "commit history diverged or was reset; cannot compare directly",
            "提交历史已分叉或重置，无法直接比对",
        )
    return base


def format_publish_status(pub_state: dict[str, Any] | None) -> str | None:
    """Render Lamp 1 (publish status) only when disk and SQLite state diverge or need attention."""
    if not isinstance(pub_state, dict):
        return None
    st = pub_state.get("state")
    zh = envcfg.lang() == "zh"
    if st == "disk_drifted":
        return (
            "发布状态：⚠️ 托管 HANDOFF.md 已被外部直接修改（与数据库上次同步不一致；写入需 realign）"
            if zh else
            "Publish status: ⚠️ managed HANDOFF.md edited externally (differs from last DB sync; realign required)"
        )
    if st == "manual_diverged":
        return (
            "发布状态：△ 手工 HANDOFF.md 与上次发布版本不同。当前读取手工文件，请核对差异。"
            if zh else
            "Publish status: △ manual HANDOFF.md differs from the last published revision. Reading the file. Review differences."
        )
    if st == "manual_unpublished":
        return (
            "发布状态：△ SQLite 检查点缺少对应的发布记录。当前读取手工 HANDOFF.md，无法判断哪份更新。"
            if zh else
            "Publish status: △ DB checkpoint lacks a matching publication record. Reading manual HANDOFF.md. Recency unknown."
        )
    if st == "unpublished_db":
        return (
            "发布状态：△ 数据库已有交接状态，但 HANDOFF.md 尚未发布"
            if zh else
            "Publish status: △ checkpoint exists in DB, but HANDOFF.md has not been published"
        )
    return None


def format_tail(
    freshness: dict[str, Any],
    claims: list[dict[str, Any]],
    *,
    manual_bloat_chars: int = 0,
    manual_warn_threshold: int = 4000,
    publish_state: dict[str, Any] | None = None,
    expired_claims: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Render publish-status lamp, freshness lamp, active/interrupted claims, and long-card notice."""
    zh = envcfg.lang() == "zh"
    lines: list[str] = []
    pub_line = format_publish_status(publish_state)
    if pub_line:
        lines.append(pub_line)
    state = freshness.get("state", "unknown")
    ref = ""
    if freshness.get("branch") and freshness.get("head_short"):
        ref = (
            f"（{freshness['branch']}@{freshness['head_short']}）"
            if zh
            else f" ({freshness['branch']}@{freshness['head_short']})"
        )
    elif freshness.get("branch"):
        ref = f"（{freshness['branch']}）" if zh else f" ({freshness['branch']})"

    if state == "fresh":
        lines.append(f"交接新鲜度：🟢 最新{ref}" if zh else f"Handoff freshness: 🟢 fresh{ref}")
    elif state == "stale":
        parts: list[str] = []
        behind = freshness.get("commits_behind")
        if behind:
            parts.append(
                f"落后 {behind} 个提交" if zh else f"{behind} commit{'s' if behind != 1 else ''} behind"
            )
        if freshness.get("reason_code") == "client_config" or freshness.get("reason") == "客户端配置文件有变化":
            parts.append(freshness["reason"])
        elif freshness.get("changed_total"):
            cnt = freshness["changed_total"]
            parts.append(
                f"另有 {cnt} 个改动文件" if zh else f"{cnt} changed file{'s' if cnt != 1 else ''}"
            )
        if zh:
            summary = "、".join(parts) or freshness.get("reason") or "工作区已有新变动"
            lines.append(f"交接新鲜度：🔴 已过期（{summary}）{ref}")
            for subj in (freshness.get("commit_subjects") or [])[:MAX_ITEMS]:
                lines.append(f"  - 新提交：{subj}")
            if freshness.get("changed_files"):
                shown = ", ".join(freshness["changed_files"][:MAX_ITEMS])
                extra = freshness.get("changed_total", 0) - len(freshness["changed_files"][:MAX_ITEMS])
                suffix = f" 等共 {freshness['changed_total']} 个" if extra > 0 else ""
                lines.append(f"  - 变动文件：{shown}{suffix}")
        else:
            summary = ", ".join(parts) or freshness.get("reason") or "workspace changed"
            lines.append(f"Handoff freshness: 🔴 stale ({summary}){ref}")
            for subj in (freshness.get("commit_subjects") or [])[:MAX_ITEMS]:
                lines.append(f"  - New commit: {subj}")
            if freshness.get("changed_files"):
                shown = ", ".join(freshness["changed_files"][:MAX_ITEMS])
                extra = freshness.get("changed_total", 0) - len(freshness["changed_files"][:MAX_ITEMS])
                suffix = f" (+{extra} more)" if extra > 0 else ""
                lines.append(f"  - Changed files: {shown}{suffix}")
    else:
        reason = freshness.get("reason") or ("无法比对" if zh else "unable to compare")
        lines.append(
            f"交接新鲜度：⚪ 无法比对（{reason}）{ref}"
            if zh
            else f"Handoff freshness: ⚪ unknown ({reason}){ref}"
        )
        if freshness.get("changed_files"):
            shown = ", ".join(freshness["changed_files"][:MAX_ITEMS])
            lines.append(f"  - 最近变动：{shown}" if zh else f"  - Recent changes: {shown}")

    now_dt = datetime.now(timezone.utc).astimezone()
    for c in (claims or [])[:3]:
        rem = ""
        try:
            exp = datetime.fromisoformat(c["expires_at"])
            mins = max(1, int((exp - now_dt).total_seconds() // 60))
            rem = f"，剩约 {mins} 分钟" if zh else f", ~{mins}m left"
        except (ValueError, KeyError):
            pass
        if zh:
            fpart = f"；涉及 {', '.join(c['files'][:3])}" if c.get("files") else ""
            lines.append(
                f"🟡 在途声明：[{c.get('actor', 'agent')}] {c.get('focus', '')}{fpart}（id={c.get('claim_id', '')}{rem}）"
            )
        else:
            fpart = f"; files {', '.join(c['files'][:3])}" if c.get("files") else ""
            lines.append(
                f"🟡 Active claim: [{c.get('actor', 'agent')}] {c.get('focus', '')}{fpart} (id={c.get('claim_id', '')}{rem})"
            )

    if expired_claims and state in ("stale", "unknown"):
        for ec in expired_claims[:2]:
            fpart = f"；涉及 {', '.join(ec['files'][:3])}" if (zh and ec.get("files")) else (
                f"; files {', '.join(ec['files'][:3])}" if ec.get("files") else ""
            )
            lines.append(
                f"⚠️ 疑似上次意外中断：[{ec.get('actor', 'agent')}] {ec.get('focus', '')}{fpart}（声明过期未释放，请先核对现场改动）"
                if zh else
                f"⚠️ Possible interrupted work: [{ec.get('actor', 'agent')}] {ec.get('focus', '')}{fpart} (claim expired unreleased; verify changes)"
            )

    if manual_bloat_chars > manual_warn_threshold:
        lines.append(
            f"（提示：手工看板当前约 {manual_bloat_chars} 字，偏长，建议将早期变更归档以保持上下文清爽）"
            if zh
            else f"(Note: manual HANDOFF.md is ~{manual_bloat_chars} chars; consider archiving older entries.)"
        )

    return lines
