"""路径解析：默认值相对于仓库位置，可用环境变量覆盖。

为什么要单独一层：这个工具最早是给一台机器写的，路径直接写死在源码里。
一旦要给别人用（或者放进公开仓库），写死的绝对路径既不可移植、也会泄露
本机用户名。现在所有「项目根目录」都从这里取，默认使用仓库父目录，
想换位置就设 `DSH_RAG_PROJECTS_ROOT`。
"""
from __future__ import annotations

import os
from pathlib import Path

import envcfg


def _env_path(suffix: str, default: Path) -> Path:
    raw = envcfg.get(suffix)
    if raw:
        return Path(raw).expanduser()
    return default


# 本仓库根目录（src/ 的上一级）
REPO_ROOT: Path = Path(__file__).resolve().parent.parent

# 运行期数据（memory.db、备份、changelog 状态）。自测用 DSH_RAG_DATA 指到临时目录。
DATA_ROOT: Path = _env_path("DATA", REPO_ROOT / "data")
WATCH_STATE: Path = DATA_ROOT / "watch-state.json"

# 被记忆的项目都放在这个目录下，一个子目录 = 一个项目。
# 默认指向本仓库的父目录。
# 可用 DSH_RAG_PROJECTS_ROOT 覆盖。
PROJECTS_ROOT: Path = _env_path(
    "PROJECTS_ROOT",
    REPO_ROOT.parent,
)

# 没有项目目录时，交接卡导出的位置。
# 必须可覆盖：自测用临时库跑，但 put_handoff 会写磁盘 —— 只隔离 DSH_RAG_DB
# 挡不住它，测试内容会覆盖生产项目的交接卡（2026-11-05 就发生过一次）。
# 自测一律把 DSH_RAG_PROJECTS_ROOT / DSH_RAG_HANDOFFS_ROOT 指到临时目录。
HANDOFFS_ROOT: Path = _env_path(
    "HANDOFFS_ROOT",
    REPO_ROOT / "data" / "handoffs",
)
