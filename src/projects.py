"""项目实体的唯一来源：`PROJECTS_ROOT`（默认 `~/Documents/Projects`）下的真实目录。

为什么要有这一层：
- 以前 project 只是 memories 表里的自由字符串，agent 写 "DSH-RAG" 和 "dsh-rag"
  会分裂成两个项目，交接卡也就各存各的；
- 现在以目录名为准，写入前先归一，保证同一个项目只有一个名字。

约定：
- 目录名（去掉 `_` 开头的缓存/工具目录）就是权威项目名；
- `工作区` / `未归类` 是保留名，不对应任何目录（零散会话、DSH 自身杂事）；
- 目录不存在时保留原名，但会 trim、压缩空格。
"""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import envcfg
import handoff_io
import paths
from handoff_io import (  # noqa: F401
    CHECKPOINT_BASELINE_HEADER,
    CHECKPOINT_BASELINE_HEADERS,
    CHECKPOINT_CARD_SEPARATOR,
    CHECKPOINT_MARKER,
    CHECKPOINT_MARKERS,
    FILE_ONLY_MARKER,
    FILE_ONLY_MARKERS,
    HANDOFF_MARKER,
    HANDOFF_MARKERS,
    LEGACY_CHECKPOINT_BASELINE_HEADER,
    LEGACY_CHECKPOINT_CARD_SEPARATOR,
    LEGACY_CHECKPOINT_MARKER,
    LEGACY_FILE_ONLY_MARKER,
    LEGACY_HANDOFF_MARKER,
    MISSING_REVISION,
    UPDATED_PREFIXES,
    HandoffConflict,
    _LEGACY_STORE_NOTE,
    _replace_with_retry,
    checkpoint_baseline_header,
    checkpoint_handoff_parts,
    handoff_lock,
    handoff_write_status,
    is_file_only_handoff,
    is_managed_checkpoint_handoff,
    read_handoff_md,
    restore_raw_bytes,
)

PROJECTS_ROOT = paths.PROJECTS_ROOT
RESERVED = ("workspace", "uncategorized", "工作区", "未归类")
ALIAS_FILE = paths.DATA_ROOT / "project-aliases.json"
REGISTRY_FILE = paths.DATA_ROOT / "project-registry.json"

_CACHE: dict[str, Any] = {"at": 0.0, "dirs": []}
_TTL = 60.0
_TEMP_DIR_PREFIXES = ("dshrag-", "lint-layers-", "wm-demo-", "pytest-", "tmp-")


def _is_temp_dir_name(name: str) -> bool:
    return name.lower().startswith(_TEMP_DIR_PREFIXES)


# Only used by synchronous, read-only pack builders. Never cache Git state or
# share data between requests, stores or concurrent HTTP workers.
_READS: ContextVar[dict | None] = ContextVar("pack_reads", default=None)


@contextmanager
def pack_reads():
    if _READS.get() is not None:
        yield
        return
    token = _READS.set({})
    try:
        yield
    finally:
        _READS.reset(token)


def once_per_pack(fn):
    @wraps(fn)
    def read(*args, **kwargs):
        cache = _READS.get()
        if cache is None or kwargs:
            return fn(*args, **kwargs)
        key = (fn, args)
        if key not in cache:
            cache[key] = fn(*args)
        return cache[key]
    return read


@once_per_pack
def registry() -> dict[str, Path]:
    """显式登记的非顶层项目路径映射：{project_name: resolved_dir}。

    文件位于 `DSH_RAG_DATA/project-registry.json`。路径支持相对 `PROJECTS_ROOT`
    或绝对路径，均校验必须位于 `PROJECTS_ROOT` 内且为真实目录，防止路径逃逸。
    """
    try:
        raw = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    try:
        root = PROJECTS_ROOT.resolve(strict=True)
    except (OSError, RuntimeError):
        return {}
    out: dict[str, Path] = {}
    for k, v in raw.items():
        name = re.sub(r"\s+", " ", str(k or "").strip())
        if not name or name in RESERVED or not isinstance(v, str) or not v.strip():
            continue
        p = Path(v.strip())
        candidate = p if p.is_absolute() else (root / p)
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError, RuntimeError):
            continue
        if resolved.is_dir():
            out[name] = resolved
    return out


def scan_dirs(force: bool = False) -> list[str]:
    """Projects 下的真实项目目录名（含显式登记的非顶层项目）。"""
    now = time.time()
    if not force and now - _CACHE["at"] < _TTL:
        return _CACHE["dirs"]
    seen: set[str] = set()
    try:
        for p in PROJECTS_ROOT.iterdir():
            if not p.is_dir():
                continue
            name = p.name
            if name.startswith(("_", ".")) or _is_temp_dir_name(name):
                continue
            seen.add(name)
    except OSError:
        pass
    seen.update(registry().keys())
    out = sorted(seen)
    _CACHE["dirs"] = out
    _CACHE["at"] = now
    return out


@once_per_pack
def aliases() -> dict[str, str]:
    """可选的人工别名表：{"记忆库": "dsh-rag"}。文件不存在就是空表。"""
    try:
        raw = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(v).strip()}


def normalize(name: str | None, known: list[str] | None = None) -> str:
    """把任意写法收敛成一个确定的项目名。

    顺序：去空白 → 压空格 → 别名表 → 大小写不敏感匹配（已知项目 ∪ 真实目录）→ 原样返回

    `known` 由调用方传入数据库里已存在的项目名。没有这一步的话，
    一个还没建目录的项目（比如只存在于记忆里的）换个大小写就会分裂成两个。
    """
    s = re.sub(r"\s+", " ", str(name or "").strip())
    if not s:
        return "未归类" if envcfg.lang() == "zh" else "uncategorized"
    if s in RESERVED:
        return s

    amap = aliases()
    if s in amap:
        s = amap[s]

    low = s.lower()
    pool: list[str] = []
    for x in list(known or []) + scan_dirs():
        if x and x not in pool:
            pool.append(x)
    for d in pool:
        if d.lower() == low:
            return d
    return s


def resolve_known(candidate: str, pool: list[str] | None = None) -> str | None:
    """把一个疑似项目名收敛到已知项目。

    归档是**从文本里猜**项目名的，猜出来经常是残缺的：
    `Projects\\my-api\\...` 会得到 `my-api`，而真实目录是 `my-api-server`；
    路径里带文件时还会得到 `README.md`。

    规则：
    - 带点的（文件名/域名）直接判负；
    - 精确匹配（大小写不敏感）优先；
    - 否则做**唯一**前缀匹配（`my-api` → `my-api-server`），多个候选时判负——
      宁可落到「工作区」，也不要瞎合并两个项目。
    """
    cand = (candidate or "").strip()
    if not cand or "." in cand:
        return None
    pool = [p for p in (pool or []) + scan_dirs() if p]
    low = cand.lower()
    for name in pool:
        if name.lower() == low:
            return name
    prefixed = [n for n in pool if n.lower().startswith(low)]
    if len(prefixed) == 1:
        return prefixed[0]
    return None


def project_dir(name: str) -> Path | None:
    """返回共享根目录下的真实项目目录（显式注册表优先，再查顶层目录）。"""
    if name in RESERVED or not name:
        return None
    reg = registry()
    if name in reg:
        return reg[name]
    low = name.lower()
    for k, v in reg.items():
        if k.lower() == low:
            return v
    if name.startswith(("_", ".")) or Path(name).name != name:
        return None
    try:
        p = PROJECTS_ROOT.resolve() / name
        return p if p.is_dir() and p.resolve() == p else None
    except (OSError, RuntimeError):
        return None


def _git_worktree_main_root(git_entry: Path) -> Path | None:
    """Resolve a linked Git worktree's `.git` pointer file back to the main repository root."""
    if not git_entry.is_file():
        return None
    try:
        raw = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw.lower().startswith("gitdir:"):
            return None
        gd_raw = raw.split(":", 1)[1].strip()
        gitdir = (git_entry.parent / gd_raw).resolve()
        common_file = gitdir / "commondir"
        if common_file.is_file():
            common_raw = common_file.read_text(encoding="utf-8", errors="ignore").strip()
            common_dir = (gitdir / common_raw).resolve()
            if common_dir.name.lower() == ".git":
                return common_dir.parent.resolve()
        if gitdir.parent.name.lower() == "worktrees" and gitdir.parent.parent.name.lower() == ".git":
            return gitdir.parent.parent.parent.resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _registered_match(directory: Path) -> str | None:
    """Return longest registered project match for directory (exact or descendant)."""
    best_name: str | None = None
    best_len = -1
    for name, reg_dir in registry().items():
        try:
            directory.relative_to(reg_dir)
        except ValueError:
            continue
        plen = len(reg_dir.parts)
        if plen > best_len:
            best_len = plen
            best_name = name
    return best_name


def project_from_cwd(cwd: str | None) -> str | None:
    """Resolve an existing working directory inside a real project (linked worktree & registry aware)."""
    if not cwd or not Path(cwd).is_absolute():
        return None
    try:
        root = PROJECTS_ROOT.resolve(strict=True)
        directory = Path(cwd).resolve(strict=True)
        if not directory.is_dir():
            return None
        reg_hit = _registered_match(directory)
        if reg_hit is not None:
            return reg_hit
        try:
            parts = directory.relative_to(root).parts
        except ValueError:
            parts = ()
        if parts and project_dir(parts[0]) is not None:
            return parts[0]
        git_hit = next((p for p in (directory, *directory.parents) if (p / ".git").exists()), None)
        if git_hit is not None and (git_hit / ".git").is_file():
            main_root = _git_worktree_main_root(git_hit / ".git")
            if main_root is not None:
                main_reg = _registered_match(main_root)
                if main_reg is not None:
                    return main_reg
                try:
                    main_parts = main_root.relative_to(root).parts
                    if main_parts and project_dir(main_parts[0]) is not None:
                        return main_parts[0]
                except ValueError:
                    pass
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def _is_linked_worktree_of(wt_path: Path, target_root: Path | None) -> bool:
    """Return True if wt_path lies inside a linked Git worktree pointing at target_root."""
    if target_root is None:
        return False
    try:
        target_res = target_root.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    git_hit = next((p for p in (wt_path, *wt_path.parents) if (p / ".git").exists()), None)
    if git_hit is None or not (git_hit / ".git").is_file():
        return False
    main_root = _git_worktree_main_root(git_hit / ".git")
    return main_root is not None and main_root == target_res


def nested_git_root(cwd: str | Path, project_root: Path) -> Path | None:
    """Return nearest nested .git repository root strictly inside project_root, ignoring own linked worktrees."""
    try:
        cwd_res = Path(cwd).resolve(strict=True)
        root_res = project_root.resolve(strict=True)
        if not cwd_res.is_relative_to(root_res):
            return None
        git_root = next((p for p in (cwd_res, *cwd_res.parents) if (p / ".git").exists()), None)
        if git_root is not None:
            gr = git_root.resolve()
            if gr != root_res and gr.is_relative_to(root_res):
                git_entry = gr / ".git"
                if git_entry.is_file():
                    main_root = _git_worktree_main_root(git_entry)
                    if main_root is not None and main_root == root_res:
                        return None
                return gr
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def verified_pack_worktree(project: str, worktree: str | Path | None) -> bool:
    """Require a concrete project root, not just a caller-supplied project name."""
    if not worktree:
        return False
    try:
        directory = Path(worktree)
        root = project_dir(project)
        if root is None or not directory.is_absolute() or not directory.is_dir():
            return False
        directory = directory.resolve(strict=True)
        root = root.resolve(strict=True)
        registered = registry()
        owners = [name for name, path in registered.items() if path == root]
        if owners and (len(owners) != 1 or owners[0].casefold() != project.casefold()):
            return False
        if not owners and not (root / ".git").is_dir():
            return False
        if not directory.is_relative_to(root):
            return _is_linked_worktree_of(directory, root) and _registered_match(directory) is None
        if (project_from_cwd(str(directory)) or "").casefold() != project.casefold():
            return False
        while directory != root:
            if (directory / ".git").exists():
                return _is_linked_worktree_of(directory, root)
            directory = directory.parent
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _nested_git_reason(nested_root: Path, parent_project: str) -> str:
    hint = unregistered_handoff_hint(nested_root)
    if hint:
        return hint
    try:
        rel = nested_root.resolve(strict=True).relative_to(PROJECTS_ROOT.resolve(strict=True)).as_posix()
    except (OSError, ValueError, RuntimeError):
        rel = nested_root.name
    if envcfg.lang() == "zh":
        return (
            f"检测到未独立登记的嵌套 Git 仓库「{rel}」（父项目：{parent_project}）。"
            f"请先登记后再操作：workspace-memory project register {nested_root.name} \"{rel}\""
        )
    return (
        f"Nested Git repository '{rel}' is not registered separately from '{parent_project}'. "
        f"Register it with: workspace-memory project register {nested_root.name} \"{rel}\""
    )


def resolve_project(
    project: str | None = None,
    worktree: str | None = None,
    *,
    strict_nested_git: bool = True,
    known: list[str] | None = None,
) -> dict[str, Any]:
    """Unified project identity resolver returning ok / ambiguous / unknown.

    Distinguishes verified matches from ambiguous mismatches (project vs worktree
    pointing to different registered projects, or unregistered nested git repos)
    while still allowing legitimate external git worktrees outside PROJECTS_ROOT.
    """
    proj_raw = (project or "").strip()
    wt_raw = (worktree or "").strip()
    wt_path: Path | None = None
    if wt_raw:
        cand = Path(wt_raw)
        if cand.is_absolute() and cand.is_dir():
            try:
                wt_path = cand.resolve(strict=True)
            except (OSError, RuntimeError):
                wt_path = None

    zh = envcfg.lang() == "zh"
    if proj_raw:
        norm_proj = normalize(proj_raw, known)
        if wt_path is not None:
            wt_proj = project_from_cwd(str(wt_path))
            is_own_wt = _is_linked_worktree_of(wt_path, project_dir(norm_proj))
            if wt_proj is not None and wt_proj.lower() != norm_proj.lower() and not is_own_wt:
                reason = (
                    f"项目参数「{norm_proj}」与 worktree 所属已登记项目「{wt_proj}」不一致：{wt_path}。"
                    "请确认目标项目后再操作。"
                    if zh else
                    f"Project '{norm_proj}' conflicts with worktree belonging to registered project '{wt_proj}': {wt_path}."
                )
                return {
                    "status": "ambiguous",
                    "project": "",
                    "worktree": wt_path,
                    "reason": reason,
                    "candidates": [norm_proj, wt_proj],
                }
            if wt_proj is not None and strict_nested_git:
                wt_root = project_dir(wt_proj)
                ng = nested_git_root(wt_path, wt_root) if wt_root is not None else None
                if ng is not None:
                    return {
                        "status": "ambiguous",
                        "project": "",
                        "worktree": wt_path,
                        "reason": _nested_git_reason(ng, wt_proj),
                        "candidates": [wt_proj, ng.name],
                    }
            return {
                "status": "ok",
                "project": proj_raw,
                "worktree": wt_path,
                "reason": "",
                "candidates": [norm_proj],
            }
        return {
            "status": "ok",
            "project": proj_raw,
            "worktree": project_dir(norm_proj),
            "reason": "",
            "candidates": [norm_proj],
        }

    if wt_path is not None:
        wt_proj = project_from_cwd(str(wt_path))
        if not wt_proj:
            reason = (
                f"无法从 worktree 识别已登记项目：{wt_path}"
                if zh else
                f"Unable to infer a registered project from worktree: {wt_path}"
            )
            return {
                "status": "unknown",
                "project": "",
                "worktree": wt_path,
                "reason": reason,
                "candidates": [],
            }
        wt_root = project_dir(wt_proj)
        if strict_nested_git and wt_root is not None:
            ng = nested_git_root(wt_path, wt_root)
            if ng is not None:
                return {
                    "status": "ambiguous",
                    "project": "",
                    "worktree": wt_path,
                    "reason": _nested_git_reason(ng, wt_proj),
                    "candidates": [wt_proj, ng.name],
                }
        return {
            "status": "ok",
            "project": wt_proj,
            "worktree": wt_path,
            "reason": "",
            "candidates": [wt_proj],
        }

    return {
        "status": "unknown",
        "project": "",
        "worktree": None,
        "reason": "",
        "candidates": [],
    }


def resolve_worktree_dir(project: str, worktree: str | None) -> Path | None:
    if worktree and isinstance(worktree, str) and worktree.strip():
        res = resolve_project(project, worktree, strict_nested_git=False)
        if res["status"] == "ok" and res["worktree"] is not None:
            return res["worktree"]
    return project_dir(project)


def register_project(name: str, directory: str | Path) -> Path:
    """将 PROJECTS_ROOT 内的子目录登记到 project-registry.json，并刷新扫描缓存。"""
    clean_name = re.sub(r"\s+", " ", str(name or "").strip())
    if not clean_name or clean_name in RESERVED:
        raise ValueError(f"无效的项目名：{name!r}")
    root = PROJECTS_ROOT.resolve(strict=True)
    raw_dir = Path(directory)
    candidate = raw_dir if raw_dir.is_absolute() else (root / raw_dir)
    resolved = candidate.resolve(strict=True)
    try:
        rel = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"项目目录必须位于工作区根目录 {root} 内：{resolved}") from exc
    if not resolved.is_dir() or not rel or rel == ".":
        raise ValueError(f"项目目录必须是工作区内的真实子目录：{resolved}")
    fallback_label = "未命名" if envcfg.lang() == "zh" else "untitled"
    safe = re.sub(r"[\\/:*?\"<>|]", "_", clean_name) or fallback_label
    fallback_path = paths.HANDOFFS_ROOT / f"{safe}.md"
    dest = resolved / "HANDOFF.md"
    fallback_bytes: bytes | None = None
    if not dest.exists() and not dest.is_symlink():
        with handoff_lock(fallback_path):
            if not fallback_path.is_symlink() and fallback_path.is_file():
                try:
                    fallback_bytes = fallback_path.read_bytes()
                except OSError:
                    fallback_bytes = None
    with handoff_lock(REGISTRY_FILE):
        try:
            data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        low = clean_name.lower()
        data = {k: v for k, v in data.items() if str(k).lower() != low}
        data[clean_name] = rel
        REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            dir=REGISTRY_FILE.parent, prefix=".registry-", suffix=".tmp",
            mode="w", encoding="utf-8", newline="\n", delete=False,
        ) as tmp:
            staged = Path(tmp.name)
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        _replace_with_retry(staged, REGISTRY_FILE)
    _CACHE["at"] = 0.0
    _CACHE["dirs"] = []
    if fallback_bytes is not None:
        with handoff_lock(dest):
            if not dest.exists() and not dest.is_symlink():
                staged_ho: Path | None = None
                try:
                    with NamedTemporaryFile(
                        dir=resolved, prefix=".handoff-", suffix=".tmp",
                        mode="wb", delete=False,
                    ) as tmp_ho:
                        staged_ho = Path(tmp_ho.name)
                        tmp_ho.write(fallback_bytes)
                    _replace_with_retry(staged_ho, dest)
                finally:
                    if staged_ho is not None:
                        with suppress(OSError):
                            staged_ho.unlink(missing_ok=True)
    return resolved


def unregistered_handoff_hint(cwd: str | Path | None) -> str | None:
    """若当前目录含 HANDOFF.md 但尚未独立登记为项目，给出直接登记命令提示。"""
    if not cwd:
        return None
    try:
        d = Path(cwd).resolve(strict=True)
        root = PROJECTS_ROOT.resolve(strict=True)
        rel = d.relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError):
        return None
    if not rel or rel == "." or not d.is_dir() or not (d / "HANDOFF.md").is_file():
        return None
    matched = project_from_cwd(str(d))
    matched_dir = project_dir(matched) if matched else None
    if matched_dir is not None and matched_dir.resolve() == d:
        return None
    return (
        f"检测到未独立登记的子目录看板 {rel}/HANDOFF.md；"
        f"可运行：workspace-memory project register {d.name} \"{rel}\""
        if envcfg.lang() == "zh"
        else f"Found unregistered handoff at {rel}/HANDOFF.md; "
        f"register with: workspace-memory project register {d.name} \"{rel}\""
    )


def handoff_path(name: str) -> Path:
    """交接看板 md 的落盘位置（统一单卡：HANDOFF.md）。"""
    d = project_dir(name)
    if d is not None:
        return d / "HANDOFF.md"
    fallback = "未命名" if envcfg.lang() == "zh" else "untitled"
    safe = re.sub(r"[\\/:*?\"<>|]", "_", name) or fallback
    return paths.HANDOFFS_ROOT / f"{safe}.md"


def write_handoff_md(
    name: str, content: str, updated_at: str, *, expected_revision: str | None = None,
    file_only: bool = False, checkpoint: bool = False, require_revision: bool = False,
) -> tuple[str, str]:
    """Publish a managed card. Compare and replace under the same file lock."""
    return handoff_io.write_handoff_to_path(
        handoff_path(name), name, content, updated_at,
        expected_revision=expected_revision, file_only=file_only,
        checkpoint=checkpoint, require_revision=require_revision,
    )


def write_raw_handoff_md(name: str, raw_content: str) -> tuple[str, str, str]:
    """Write HANDOFF.md verbatim (no added headers/markers/timestamps) under handoff_lock."""
    return handoff_io.write_raw_handoff_to_path(handoff_path(name), raw_content)
