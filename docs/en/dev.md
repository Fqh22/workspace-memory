# Development & Testing

## Prerequisites

Git and Python 3.10+. Runtime uses 5 lightweight packages (`filelock`, `httpx`, `loguru`, `starlette`, `uvicorn`); optional extras are `numpy` and `zstandard`; dev extras are `pytest`, `pytest-cov`, `hypothesis`, and `ruff`. Node.js 18+ is required for the optional DSH panel static test (`scripts/selftest_plugin.mjs`).

Embeddings default to `off`; optional semantic recall supports only OpenAI-compatible `/embeddings` (`WORKSPACE_MEMORY_EMBED=openai`).

## Offline Self-Test Matrix

All tests run in isolated temporary directories with embeddings disabled:

```sh
ruff check src
python -B -m pytest tests/ -v
python -B scripts/run_selftests.py --plugin
python -B scripts/rehearse_prod_db.py
```

Targeted checks:

```sh
python -B scripts/selftest_projects.py
python -B scripts/selftest_defaults.py
python -B scripts/selftest_mainstream.py
```

On Windows consoles, set `PYTHONIOENCODING=utf-8`.

## Wheel Acceptance Check

Build in an isolated directory and verify `uvx` installation, tool profiles, hooks, uninstall preservation, README practice commands, and `docs/install.md` / `docs/en/install.md` JSON examples outside the checkout:

```sh
uv build --out-dir dist/check
python -B scripts/selftest_wheel.py dist/check
```

## Conventions

- **Lightweight runtime deps**: keep runtime dependencies limited to `filelock`, `httpx`, `loguru`, `starlette`, and `uvicorn` (no heavyweight external servers or vector databases).
- **Import boundaries**: `scripts/check_imports.py` verifies no circular imports and keeps core modules depending only on `envcfg`.
- **Environment isolation**: isolate `HOME`, `USERPROFILE`, `CODEX_HOME`, `WORKSPACE_MEMORY_*`, and `DSH_RAG_*` in every test, and close SQLite handles explicitly on Windows.
- **Fail-open & privacy**: hooks never block edits on transient failures and never store raw decision text, paths, prompts, or plaintext session IDs in `*.hooks.sqlite3`.

## Publishing to Official MCP Registry

After tagging a release and confirming the matching version is live on PyPI and `server.json`:

```sh
mcp-publisher login github
mcp-publisher publish
```
