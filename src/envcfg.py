"""Read Workspace Memory settings from current or legacy environment names.

The project originally used the `DSH_RAG_*` prefix. New installs may set
`WORKSPACE_MEMORY_*` instead. A non-empty current name wins; otherwise the
legacy name is used. Blank values count as unset.
"""
from __future__ import annotations

import os

CURRENT_PREFIX = "WORKSPACE_MEMORY_"
LEGACY_PREFIX = "DSH_RAG_"

SUFFIXES = (
    "PROJECTS_ROOT",
    "DATA",
    "DB",
    "HANDOFFS_ROOT",
    "EMBED",
    "SAVE_LAST_PACK",
    "DOCTOR_DSH",
    "TOOL_PROFILE",
    "TOKEN",
    "PROJECT_AUTHORITY",
    "STARTUP_ARCHIVE",
    "SCAN_SECONDS",
    "LOG_DIR",
    "AUTO_INJECT",
    "EMBED_BASE_URL",
    "EMBED_MODEL",
    "EMBED_DIM",
    "EMBED_API_KEY",
    "ROOT",
    "PYTHON",
    "LANG",
)


def get(suffix: str, default: str = "") -> str:
    """Return the first non-empty value for WORKSPACE_MEMORY_* then DSH_RAG_*."""
    for prefix in (CURRENT_PREFIX, LEGACY_PREFIX):
        raw = os.environ.get(prefix + suffix)
        if raw is not None and raw.strip():
            return raw.strip()
    return default


def apply_aliases() -> None:
    """Copy current names onto unset legacy names so older readers still work."""
    for suffix in SUFFIXES:
        current = os.environ.get(CURRENT_PREFIX + suffix)
        legacy = os.environ.get(LEGACY_PREFIX + suffix)
        if current and current.strip() and not (legacy and legacy.strip()):
            os.environ[LEGACY_PREFIX + suffix] = current.strip()


def lang() -> str:
    """Output language for rendered handoffs/packs/freshness: 'en' (default) or 'zh'."""
    if get("LANG").lower().startswith("zh"):
        return "zh"
    return "en"


apply_aliases()
