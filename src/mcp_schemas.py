"""Declarative MCP tool definitions, annotations and profiles (imports only envcfg)."""
from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path
from typing import Any

import envcfg

SERVER_NAME = "workspace-memory"


def _resolve_server_version() -> str:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    if pyproject.is_file():
        try:
            in_project = False
            for line in pyproject.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_project = stripped == "[project]"
                    continue
                if in_project:
                    m = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
                    if m:
                        return m.group(1)
        except OSError:
            pass
    try:
        return _pkg_version("workspace-memory")
    except PackageNotFoundError:
        return "1.5.0"


SERVER_VERSION = _resolve_server_version()
DEFAULT_PROTOCOL = "2025-06-18"

SERVER_INSTRUCTIONS = (
    "Cross-client workspace memory and multi-agent handoff server. "
    "Call handoff_pack(project, worktree?) at session start, before editing core code, or after interruption "
    "to check freshness status and active claims. Optionally call work_claim before editing shared modules. "
    "Before wrapping up, call checkpoint_put with expected_revision, worktree, actor and claim_id to save "
    "verified progress. On revision conflict, re-read the handoff and merge the other agent's validation and done items."
)

LITE_TOOL_NAMES = frozenset({"handoff_pack", "checkpoint_put", "remember", "recall", "doctor"})

CORE_TOOL_NAMES = frozenset({
    "handoff_pack",
    "handoff_get",
    "handoff_put",
    "checkpoint_get",
    "checkpoint_put",
    "work_claim",
    "work_release",
    "recall",
    "remember",
    "memory_update",
    "memory_recent",
    "memory_stats",
    "doctor",
})

_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_WRITE_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

HANDOFF_REVISION_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": "Required when a managed HANDOFF.md exists; pass the expected_revision you just read.",
}


def resolve_tool_profile(transport: str) -> str:
    """Resolve active tool profile from env or default to 'core' for both HTTP and stdio."""
    raw = envcfg.get("TOOL_PROFILE").lower()
    if raw in ("lite", "core", "full"):
        return raw
    return "core"


def visible_tools(profile: str, tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    source = TOOLS if tools is None else tools
    if profile == "lite":
        return [t for t in source if t.get("name") in LITE_TOOL_NAMES]
    if profile == "core":
        return [t for t in source if t.get("name") in CORE_TOOL_NAMES]
    return source


TOOLS: list[dict[str, Any]] = [
    {
        "name": "recall",
        "description": (
            "Search project memory (local FTS5 keyword, optional OpenAI-compatible vector, and path matching). "
            "Use when recalling prior decisions, pitfalls, or cross-session context. "
            "Provide query, path, or ids. Defaults to active memories in the current stdio project; "
            "HTTP callers must pass project or explicitly set all_projects=true."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language query or keywords (optional when filtering by path or ids)."},
                "project": {"type": "string", "description": "Project name; defaults to the stdio working directory project."},
                "all_projects": {"type": "boolean", "description": "Search across all projects explicitly; cannot be combined with project."},
                "include_workspace": {
                    "type": "boolean",
                    "description": "Include shared workspace-level rules/decisions when searching within a project.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Optional workspace-relative file path used to match workspace-scoped rules.",
                },
                "path": {"type": "string", "description": "Optional file or directory path to match path-scoped decisions and pitfalls."},
                "ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional memory IDs to fetch directly and verify active status.",
                },
                "limit": {"type": "integer", "description": "Maximum results to return (default 8, max 50)."},
                "kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Filter by kind: handoff, decision, fact, todo, pitfall, session, etc.",
                },
                "include_superseded": {
                    "type": "boolean",
                    "description": "Include superseded records (default false).",
                },
                "record_usage": {
                    "type": "boolean",
                    "description": "Increment recall hit count on returned memories (default true; pass false for internal lookups).",
                },
            },
        },
    },
    {
        "name": "pages_search",
        "description": (
            "Search paragraph-level excerpts in indexed long documents (page layer). "
            "Use recall for concise facts/decisions and pages_search for detailed procedures, commands, or steps."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language search query."},
                "project": {"type": "string", "description": "Optional project filter; omit to search all projects."},
                "limit": {"type": "integer", "description": "Maximum excerpts to return (default 3)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "pages_index",
        "description": (
            "List indexed long documents with title, summary, and staleness status. "
            "Cheaper than reading full documents into context."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project filter; omit to list all projects."},
                "limit": {"type": "integer", "description": "Maximum documents to return (default 40)."},
            },
        },
    },
    {
        "name": "remember",
        "description": (
            "Save a durable decision, pitfall, environment fact, or todo to project memory. "
            "Avoid temporary debugging noise. Identical content is deduplicated automatically."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name matching the repository directory."},
                "kind": {
                    "type": "string",
                    "description": "Record kind: decision, fact, todo, or pitfall.",
                },
                "title": {"type": "string", "description": "Concise one-line title."},
                "content": {"type": "string", "description": "Full explanation: context, decision, and impact."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional relative file or glob patterns (e.g. src/store.py, src/**/*.py) for path-scoped recall.",
                },
                "replace_paths": {
                    "type": "boolean",
                    "description": "When rebinding paths on an existing active memory with matching project/kind/title/content, set true with the full replacement paths list.",
                },
                "supersedes_id": {
                    "type": "integer",
                    "description": "Optional existing memory ID to mark as superseded by this record.",
                },
                "expires_at": {
                    "type": "string",
                    "description": "Optional review/expiration date (YYYY-MM-DD or ISO-8601) surfaced in handoff_pack and doctor.",
                },
                "revisit_when": {
                    "type": "string",
                    "description": "Optional condition explaining when a decision should be reconsidered.",
                },
                "scope": {
                    "type": "string",
                    "enum": ["project", "workspace"],
                    "description": "Optional rule scope: project (default) or workspace.",
                },
                "priority": {
                    "type": "string",
                    "enum": ["normal", "guardrail"],
                    "description": "Optional rule priority: normal (default) or guardrail (prioritized safety rule).",
                },
            },
            "required": ["project", "kind", "title", "content"],
        },
    },
    {
        "name": "handoff_get",
        "description": "Read the full published HANDOFF.md for a project (falls back to SQLite if no file exists).",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string", "description": "Project name."}},
            "required": ["project"],
        },
    },
    {
        "name": "handoff_put",
        "description": "Replace a project's published handoff markdown directly. Use checkpoint_put for structured updates.",
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name."},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
                "content": {
                    "type": "string",
                    "description": "Markdown handoff body (progress, decisions, next steps, open questions).",
                },
                "session_id": {"type": "string", "description": "Optional source session ID."},
            },
            "required": ["project", "content"],
        },
    },
    {
        "name": "memory_update",
        "description": (
            "Update an existing ordinary memory record by ID to fix stale or incorrect text. "
            "Omitted fields stay unchanged. Refuses structured handoff, checkpoint, and baseline records."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "integer", "description": "Memory ID returned by recall or memory_recent."},
                "title": {"type": "string", "description": "New title; omit to keep unchanged."},
                "content": {"type": "string", "description": "New content; omit to keep unchanged."},
                "expires_at": {
                    "type": "string",
                    "description": "Optional review/expiration date (YYYY-MM-DD or ISO-8601); pass empty string to clear.",
                },
                "feedback": {
                    "type": "string",
                    "enum": ["helpful", "stale"],
                    "description": "Optional retrieval feedback rating to boost (helpful) or demote (stale) future ranking.",
                },
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_recent",
        "description": "List recently written memories to inspect what is stored.",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project filter; omit for all projects."},
                "limit": {"type": "integer", "description": "Maximum records to return (default 20)."},
            },
        },
    },
    {
        "name": "memory_stats",
        "description": "Show database statistics: memory count, vector count, projects, and schema version.",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "archive_sessions",
        "description": (
            "Scan DeepSeek Harness (DSH) session logs and store summaries of unarchived sessions. "
            "Optional project filter."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project filter; omit for all projects."},
                "limit": {"type": "integer", "description": "Maximum sessions to process (default 10)."},
            },
        },
    },
    {
        "name": "handoff_pack",
        "description": (
            "Build the layered project context pack (baseline, optional facts, current state, next steps) "
            "plus freshness indicator, active claims, and expected_revision. Prefer this over handoff_get at session start."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name (optional when worktree identifies the repository)."},
                "budget_tokens": {"type": "integer", "description": "Approximate token budget (default 3000)."},
                "with_meta": {
                    "type": "boolean",
                    "description": "Include memory IDs/kinds on fact entries (default false for stable prefix caching).",
                },
                "worktree": {
                    "type": "string",
                    "description": "Optional absolute path to the caller's working tree for project detection and freshness checks.",
                },
            },
        },
    },
    {
        "name": "checkpoint_put",
        "description": (
            "Write or merge structured project state (goal, next, validation, done, files, open_questions) "
            "and sync HANDOFF.md. Keep baseline stable (stack, layout, guardrails) to preserve prefix caching."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name (optional when worktree identifies the repository)."},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
                "baseline": {"type": "string", "description": "Stable project baseline (change rarely)."},
                "goal": {"type": "string", "description": "Current goal."},
                "done": {"type": "array", "items": {"type": "string"}, "description": "Completed items."},
                "doing": {"type": "array", "items": {"type": "string"}, "description": "In-progress items."},
                "next": {"type": "array", "items": {"type": "string"}, "description": "Concrete next steps."},
                "validation": {"type": "array", "items": {"type": "string"}, "description": "Checks actually run and their results."},
                "open_questions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Open questions to resolve next.",
                },
                "files": {
                    "type": "array",
                    "description": "Key files: [{path, why}].",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "why": {"type": "string"},
                        },
                        "additionalProperties": True,
                    },
                },
                "session_id": {"type": "string", "description": "Optional source session ID."},
                "worktree": {"type": "string", "description": "Optional absolute working tree path for project lookup and snapshot anchoring."},
                "actor": {"type": "string", "description": "Optional writer identifier (e.g. codex, claude, antigravity)."},
                "claim_id": {"type": "string", "description": "Optional active claim ID to auto-release when publication succeeds or preserves manual HANDOFF.md."},
                "pin_decisions": {
                    "type": "array",
                    "description": "Optional durable decisions/pitfalls to save via remember in the same handoff call (max 8).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "description": "decision (default), pitfall, fact, or todo."},
                            "title": {"type": "string", "description": "Concise title."},
                            "content": {"type": "string", "description": "Context, rule, and impact."},
                            "paths": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Optional relative file paths or globs.",
                            },
                            "supersedes_id": {"type": "integer", "description": "Optional older memory ID to supersede."},
                            "expires_at": {"type": "string", "description": "Optional review/expiration date (YYYY-MM-DD or ISO-8601)."},
                        },
                        "required": ["title", "content"],
                    },
                },
                "append": {
                    "type": "boolean",
                    "description": "When true, append and deduplicate list fields instead of replacing existing entries.",
                },
                "realign": {
                    "type": "boolean",
                    "description": "When true, explicitly realign an externally edited managed HANDOFF.md from the supplied full fields (resetting stale DB fields).",
                },
                "source_refs": {
                    "type": "array",
                    "description": "Verified session event pointers.",
                    "items": {
                        "type": "object",
                        "properties": {"session_id": {"type": "string"}, "seq": {"type": "integer", "minimum": 0}},
                        "required": ["session_id", "seq"],
                    },
                },
            },
            "required": [],
        },
    },
    {
        "name": "work_claim",
        "description": (
            "Declare the module or files you are actively editing so concurrent agents avoid collisions. "
            "Expires automatically after ttl_minutes (default 120); pass claim_id to checkpoint_put to auto-release."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name (optional when worktree identifies the repository)."},
                "actor": {"type": "string", "description": "Agent identifier (e.g. codex, claude, antigravity, cursor)."},
                "focus": {"type": "string", "description": "Short summary of active work."},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Expected files or modules."},
                "worktree": {"type": "string", "description": "Optional absolute working tree path."},
                "ttl_minutes": {"type": "integer", "description": "Claim lifetime in minutes (default 120)."},
            },
            "required": ["actor", "focus"],
        },
    },
    {
        "name": "work_release",
        "description": "Release one or more active work claims by claim_id or by project + actor.",
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "claim_id": {"type": "string", "description": "Claim ID to release."},
                "project": {"type": "string", "description": "Optional project name."},
                "actor": {"type": "string", "description": "Optional agent identifier used with project."},
            },
        },
    },
    {
        "name": "checkpoint_get",
        "description": "Read a project's raw structured checkpoint fields and any pending draft.",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string", "description": "Project name."}},
            "required": ["project"],
        },
    },
    {
        "name": "cache_stats",
        "description": "Summarize DeepSeek Harness (DSH) session prompt-cache hit rates and compaction events.",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project filter; omit for all projects."},
                "limit": {"type": "integer", "description": "Recent sessions to inspect (default 20)."},
            },
        },
    },
    {
        "name": "doctor",
        "description": "Run diagnostics on schema version, FTS/vector consistency, orphan projects, and pending drafts.",
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cleanup",
        "description": (
            "Preview (or soft-archive with apply=true) stale session summaries, superseded handoffs, "
            "and unreviewed drafts. Archived records can be restored."
        ),
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "apply": {"type": "boolean", "description": "Apply soft-archival (default false, dry-run plan only)."},
            },
        },
    },
    {
        "name": "checkpoint_promote",
        "description": "Merge an auto-generated checkpoint draft into the active checkpoint and publish HANDOFF.md.",
        "annotations": dict(_WRITE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Project name."},
                "expected_revision": HANDOFF_REVISION_SCHEMA,
                "realign": {
                    "type": "boolean",
                    "description": "When true, explicitly realign an externally edited managed HANDOFF.md from the draft.",
                },
            },
            "required": ["project"],
        },
    },
]

PROMPTS: list[dict[str, Any]] = [
    {
        "name": "resume",
        "description": "Resume work from the current workspace handoff, verify Git freshness, and list active claims.",
        "arguments": [
            {
                "name": "project",
                "description": "Project name (defaults to the current stdio repository).",
                "required": False,
            },
            {
                "name": "budget_tokens",
                "description": "Approximate token budget for the handoff pack (default 3000).",
                "required": False,
            },
        ],
    },
    {
        "name": "handoff",
        "description": "Publish a verified checkpoint to HANDOFF.md before switching agents or ending the session.",
        "arguments": [
            {
                "name": "project",
                "description": "Project name (defaults to the current stdio repository).",
                "required": False,
            },
            {
                "name": "actor",
                "description": "Agent identifier recorded in the snapshot (e.g. claude, codex, cursor).",
                "required": False,
            },
        ],
    },
    {
        "name": "remember-rule",
        "description": "Save a durable path-scoped decision or pitfall so future edits automatically surface it.",
        "arguments": [
            {
                "name": "project",
                "description": "Project name (defaults to the current stdio repository).",
                "required": False,
            },
            {
                "name": "path",
                "description": "Relative file path or glob pattern to bind (e.g. src/pay*.py).",
                "required": False,
            },
            {
                "name": "topic",
                "description": "Short topic or constraint to capture.",
                "required": False,
            },
        ],
    },
]

RESOURCE_TEMPLATES: list[dict[str, Any]] = [
    {
        "uriTemplate": "workspace-memory://projects/{project}/handoff",
        "name": "project-handoff",
        "title": "Project HANDOFF.md",
        "description": "Published HANDOFF.md markdown for a project.",
        "mimeType": "text/markdown",
    },
    {
        "uriTemplate": "workspace-memory://projects/{project}/pack",
        "name": "project-pack",
        "title": "Project Context Pack",
        "description": "Layered context pack with Git freshness status, active claims, and expected_revision.",
        "mimeType": "text/markdown",
    },
    {
        "uriTemplate": "workspace-memory://projects/{project}/decisions",
        "name": "project-decisions",
        "title": "Project Decisions & Pitfalls",
        "description": "Active path-scoped decisions and pitfalls for a project.",
        "mimeType": "text/markdown",
    },
]
