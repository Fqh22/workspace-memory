# Contributing

Thank you for contributing to Workspace Memory!

## Requirements

- Git and Python 3.10+ (5 lightweight runtime deps: `filelock`, `httpx`, `loguru`, `starlette`, `uvicorn`; optional `numpy`, `zstandard`; dev `pytest`, `pytest-cov`, `hypothesis`, `ruff`)
- Optional: Node.js 18+ for the DSH panel static test (`scripts/selftest_plugin.mjs`)
- Optional: `uv` for building and verifying offline wheels

## Running Checks

All self-tests run in isolated temporary directories and keep embeddings set to `off`:

```sh
# Static lint, stateful/concurrency pytest suite, and read-only prod DB rehearsal
ruff check src
python -B -m pytest tests/ -v
python -B scripts/rehearse_prod_db.py

# Full offline CI matrix (imports, defaults, storage, hooks, MCP, HTTP, mainstream checks, plugin)
python -B scripts/run_selftests.py --plugin

# Fast targeted check
python -B scripts/selftests/selftest_projects.py

# Offline wheel and README/install.md contract verification
uv build --out-dir dist/check
python -B scripts/selftest_wheel.py dist/check
```

On Windows consoles, set `PYTHONIOENCODING=utf-8`.

## Architecture Rules

1. **Lightweight runtime dependencies** (`filelock`, `httpx`, `loguru`, `starlette`, `uvicorn`); no heavyweight external servers or vector databases.
2. **Import boundaries** enforced by `scripts/check_imports.py`: no circular imports; core modules (`envcfg`, `paths`, `schema`, `card`, `engine`, `mcp_schemas`, `transport_http`, `store_collab`, `merge`) may only import `envcfg`.
3. **Python 3.10 compatibility**: keep the fallback TOML parser in `src/wm_antigravity.py` tested.
4. **Test isolation**: always isolate `HOME`, `USERPROFILE`, `CODEX_HOME`, `WORKSPACE_MEMORY_*`, and `DSH_RAG_*`, and explicitly close SQLite connections on Windows.
5. **Fail-open hooks**: hooks must never block edits on transient failures or persist raw prompts/paths/session IDs in `*.hooks.sqlite3`.

## Pull Requests

- Keep changes focused and include offline regression tests for new behavior or bug fixes.
- Update both English docs (`docs/en/`) and Chinese docs (`docs/`) when changing user-facing defaults, CLI flags, or MCP schemas.
- Never commit API keys, `.env` files, databases, or generated `HANDOFF.md` state from local workspaces.
