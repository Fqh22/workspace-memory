# Workspace Memory Contributor Guide

- Start with [README.md](README.md) and [HANDOFF.md](HANDOFF.md). Run `git status -sb` before making edits and preserve existing uncommitted changes.
- Keep core runtime dependencies lightweight (`filelock`, `httpx`, `loguru`, `starlette`, `uvicorn`), and preserve import boundaries checked by `scripts/check_imports.py`.
- All tests must isolate `HOME`, `USERPROFILE`, `CODEX_HOME`, `WORKSPACE_MEMORY_*`, and `DSH_RAG_*`, keep `WORKSPACE_MEMORY_EMBED=off`, and close SQLite handles explicitly on Windows. Never touch production databases or running client configs.
- Fast targeted check: `python -B scripts/selftest_projects.py`.
- Static lint: `ruff check src`.
- Stateful & concurrency pytest suite: `python -B -m pytest tests/ -v`.
- Full offline CI matrix: `python -B scripts/run_selftests.py --plugin` (set `PYTHONIOENCODING=utf-8` on Windows consoles).
- Pre-release production DB rehearsal (read-only copy): `python -B scripts/rehearse_prod_db.py`.
- Distribution acceptance check: `uv build --out-dir dist/check && python -B scripts/selftest_wheel.py dist/check`.
- Prefer `WORKSPACE_MEMORY_*` environment variables (legacy `DSH_RAG_*` aliases remain supported). Default output language is `en`; keep `WORKSPACE_MEMORY_LANG=zh` working.
- Review paths, session pointers, and disclosure scope before committing or publishing handoff content; never commit secrets, tokens, `.db` files, or private `HANDOFF.md` contents.
