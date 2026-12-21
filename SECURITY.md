# Security Policy

## Scope and Data Boundaries

Workspace Memory is designed as a **local-first** MCP server and CLI:

- **Local storage**: Active handoffs live in `<repo>/HANDOFF.md`; structured history, decisions, and optional vectors live in SQLite under `~/.workspace-memory/<hash>/memory.db` (or `WORKSPACE_MEMORY_DATA`).
- **No background model calls by default**: Embeddings default to `off`. Only when you explicitly set `WORKSPACE_MEMORY_EMBED=openai` does Workspace Memory send text to your configured OpenAI-compatible `/embeddings` endpoint.
- **No secret storage in hook logs**: The companion `*.hooks.sqlite3` database stores hashed session keys, decision fingerprints, integer pending memory IDs, and aggregate counts—never prompts, patches, raw file paths, or plaintext session IDs.
- **Client forwarding**: Once an MCP tool or hook returns context to your coding client (Claude Code, Codex, Antigravity, Cursor, VS Code, etc.), how that text is sent to a remote model provider is governed by your client's settings.
- **Safe HTTP defaults**: Loopback HTTP mode binds to loopback addresses, validates `Host` and `Origin` against DNS rebinding and cross-site writes, rejects non-JSON `POST /mcp`, and supports optional Bearer auth via `WORKSPACE_MEMORY_TOKEN`.
- **Safe config edits**: `setup` and `uninstall` refuse symlinked paths inside the target root, detect duplicate/conflicting entries, preserve manual edits, and record ownership receipts before writing.

## Reporting a Vulnerability

Please **do not** open a public issue with sensitive details, tokens, or reproduction payloads targeting private data.

Instead, report security vulnerabilities privately via [GitHub Security Advisories](https://github.com/Fqh22/workspace-memory/security/advisories/new). Include:

1. Affected version (`workspace-memory --version`) and OS/Python version.
2. Minimal reproduction steps using a disposable temporary directory.
3. Expected vs. actual behavior and potential impact.

We aim to acknowledge reports within 72 hours and ship verified fixes promptly.
