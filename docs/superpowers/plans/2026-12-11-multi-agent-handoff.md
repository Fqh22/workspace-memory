# dsh-rag Multi-Agent Handoff & Freshness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade `dsh-rag` (`workspace-memory`) with non-top-level project path registry, objective workspace freshness detection (fresh / stale / unknown), lightweight multi-agent work claims, write-side bloat guards, and HTTP (`core`) vs stdio (`full`) tool profile splitting so Antigravity / Codex / Grok / WorkBuddy / DSH collaborate without stale handoffs or context bloat.

**Architecture:** Preserve the existing SQLite store, file-locked atomic `HANDOFF.md` publisher, revision check, and cache-prefix `build_pack` layout. Add schema v7 tables (`handoff_snapshots`, `work_claims`), a dedicated `src/freshness.py` module for Git/non-Git snapshot capture and three-state comparison, write-side snapshot caps in `Store.checkpoint_put`, and profile-based tool filtering in `src/server.py` with tail-only freshness/claim rendering.

**Tech Stack:** Python 3.10+ stdlib (`sqlite3`, `subprocess`, `hashlib`, `pathlib`, `json`), existing `dsh-rag` test scripts (`scripts/selftest_*.py`), Node.js for `scripts/selftest_plugin.mjs`.

**Spec:** [2026-12-11-multi-agent-handoff-design.md](../specs/2026-12-11-multi-agent-handoff-design.md)

## Global Constraints

- All tests must run in isolated temp directories (`DSH_RAG_DATA`, `DSH_RAG_DB`, `DSH_RAG_PROJECTS_ROOT`, `DSH_RAG_HANDOFFS_ROOT`) with `DSH_RAG_EMBED=off`, `DSH_RAG_STARTUP_ARCHIVE=0`, `PYTHONIOENCODING=utf-8`.
- Never emit a false green (`fresh`) when worktrees diverge, git times out, or published `revision` lacks a matching snapshot; always return `unknown`.
- Never inject dynamic freshness/claim lines into `build_pack` prefix text or reduce prefix `budget_tokens`; append only to response tail with strict caps (1 line when fresh & idle; max 5 changes / 3 claims when non-empty).
- Preserve existing `dsh-rag/HANDOFF.md` uncommitted changes; preserve manual `HANDOFF.md` files; preserve full DSH tools in stdio mode by default.
- Never auto-delete orphan projects during this upgrade.

## Review Focus

1. `HANDOFF.md` self-trigger: modifying or publishing `HANDOFF.md` itself must be excluded from dirty working tree digest so publishing never triggers `stale` immediately after `synced`.
2. Multi-worktree divergence: publishing from worktree A and calling `handoff_pack(worktree=B)` where B has unmerged commits or diverged history must return `unknown`, never `fresh`.
3. Published revision mismatch: manually editing `HANDOFF.md` after a `synced` publish changes file SHA-256 (`revision`); `handoff_pack` must return `unknown` rather than matching the stale snapshot.
4. Explicit claim release safety: `checkpoint_put` must only auto-release a claim when `publication.status == "synced"` AND `claim_id` is explicitly passed and valid; failed/conflict publishes must keep the claim active.
5. HTTP `core` vs stdio `full` parity: disabled tools in `core` mode must be absent from `tools/list` AND rejected by `tools/call`; stdio `full` mode must keep `archive_sessions` and `cache_stats` callable.

---

### Task 1: Project Path Registry & Non-Top-Level Directory Resolution

**Files:**
- Modify: `dsh-rag/src/projects.py`
- Create/Update Test: `dsh-rag/scripts/selftest_projects.py`

**Interfaces:**
- Produces in `src/projects.py`:
  - `REGISTRY_FILE: Path` (derived from `paths.DATA_ROOT / "project-registry.json"`)
  - `registry() -> dict[str, Path]` (validated absolute real paths under allowed roots, skipping broken/escaping symlinks)
  - `project_dir(name: str) -> Path | None` (checks `registry()` first, then top-level `PROJECTS_ROOT / name`)
  - `project_from_cwd(cwd: str | None) -> str | None` (longest registered path match first, then top-level directory match)
  - `scan_dirs(force: bool = False) -> list[str]` (union of top-level dirs and registered project keys, sorted)

- [ ] **Step 1:** Add unit tests to `scripts/selftest_projects.py` covering `project-registry.json` relative path (`_drafts/network-proxy`), nested path (`art-studio/video/gardenia-greenfield`), longest-prefix match in `project_from_cwd`, and rejection of escaping paths/symlinks.
- [ ] **Step 2:** Run `python -B scripts/selftest_projects.py` and confirm new assertions fail.
- [ ] **Step 3:** Implement `registry()` and update `scan_dirs()`, `project_dir()`, `project_from_cwd()` in `src/projects.py`.
- [ ] **Step 4:** Run `python -B scripts/selftest_projects.py` and confirm PASS.

---

### Task 2: Schema v7 Migration & Snapshot/Claim Storage Layer

**Files:**
- Modify: `dsh-rag/src/schema.py`
- Modify: `dsh-rag/src/store.py`
- Create Test: `dsh-rag/scripts/selftest_collab.py`

**Interfaces:**
- Produces in `src/schema.py`:
  - `SCHEMA_VERSION = 7`
  - Tables `handoff_snapshots` and `work_claims` created in fresh DB and via additive v6 → v7 migration in `ensure()`.
- Produces in `src/store.py`:
  - `Store.save_snapshot(project: str, revision: str, snapshot: dict[str, Any]) -> None`
  - `Store.get_snapshot(project: str, revision: str) -> dict[str, Any] | None`
  - `Store.claim_work(project: str, actor: str, focus: str, *, files: list[str] | None = None, worktree: str | None = None, ttl_minutes: int = 120) -> dict[str, Any]`
  - `Store.release_work(*, claim_id: str | None = None, project: str | None = None, actor: str | None = None) -> int`
  - `Store.active_claims(project: str, *, limit: int = 3) -> list[dict[str, Any]]` (auto-filters expired claims by `expires_at > now_iso()`)

- [ ] **Step 1:** Write tests in `scripts/selftest_collab.py` for v6 → v7 migration, snapshot save/lookup by `(project, revision)`, claim create/list/TTL-expiry, and explicit `claim_id` release.
- [ ] **Step 2:** Run `python -B scripts/selftest_collab.py` and confirm FAIL.
- [ ] **Step 3:** Implement schema v7 migration in `src/schema.py` and snapshot/claim methods in `src/store.py` (keeping only latest 20 snapshots per project).
- [ ] **Step 4:** Run `python -B scripts/selftest_collab.py` and `python -B scripts/selftest_store.py` and confirm PASS.

---

### Task 3: Workspace Freshness Capture & Three-State Evaluator

**Files:**
- Create: `dsh-rag/src/freshness.py`
- Modify Test: `dsh-rag/scripts/selftest_collab.py`

**Interfaces:**
- Produces in `src/freshness.py`:
  - `capture_snapshot(target_dir: Path, *, tracked_files: list[str] | None = None, actor: str = "", handoff_rel: str = "HANDOFF.md") -> dict[str, Any]`
  - `evaluate_freshness(saved: dict[str, Any] | None, current_dir: Path | None, *, handoff_rel: str = "HANDOFF.md", tracked_files: list[str] | None = None) -> dict[str, Any]`
    Returns `{"state": "fresh"|"stale"|"unknown", "reason": str, "commits_behind": int, "commit_subjects": list[str], "changed_files": list[str], "changed_total": int, "worktree": str, "branch": str}`
  - `format_tail(freshness: dict[str, Any], claims: list[dict[str, Any]], *, manual_bloat_chars: int = 0) -> list[str]`
    Returns compact tail lines: 1 line when `fresh` and no claims; capped at 5 changes and 3 claims otherwise.

- [ ] **Step 1:** Add tests to `scripts/selftest_collab.py` for:
  - Git repo `fresh` immediately after capture (even when `HANDOFF.md` is modified — self-trigger excluded);
  - Git repo `stale` after new commit (reports count & subject) and after dirty edit on tracked file (even second edit to same dirty file detected via content hash);
  - Git worktree divergence (two worktrees of same repo, unmerged commit) returns `unknown`;
  - Missing saved snapshot / manual edit changing `revision` returns `unknown`;
  - Non-Git directory returns `fresh` when unchanged and `unknown` (weak signal) when files change.
- [ ] **Step 2:** Run `python -B scripts/selftest_collab.py` and confirm FAIL.
- [ ] **Step 3:** Implement `src/freshness.py` with 2s subprocess timeout on all `git` calls, `HANDOFF.md` exclusion, tracked-file content hashing, and concise `format_tail`.
- [ ] **Step 4:** Run `python -B scripts/selftest_collab.py` and confirm PASS.

---

### Task 4: Write-Side Bloat Guards & Manual Card Warning

**Files:**
- Modify: `dsh-rag/src/store.py`
- Modify: `dsh-rag/src/card.py`
- Modify Test: `dsh-rag/scripts/selftest_pack.py`

**Interfaces:**
- Produces in `src/card.py`:
  - `CHECKPOINT_LIMITS = {"done": 6, "next": 5, "validation": 5, "doing": 4, "files": 10, "open_questions": 5}`
  - `MANUAL_CARD_WARN_CHARS = 4000`
  - `trim_checkpoint_meta(meta: dict[str, Any]) -> tuple[dict[str, Any], list[str]]` (keeps newest tail items up to limit; returns trimmed copy and list of trimmed field names)
- Consumes in `src/store.py`:
  - `Store.checkpoint_put(..., trim_report: list[str] | None = None)` calls `trim_checkpoint_meta` before rendering/saving.

- [ ] **Step 1:** Add tests in `scripts/selftest_pack.py` verifying oversized `done` (10 items) and `files` (15 items) are trimmed to caps while preserving `goal`/`next`/`validation`, and `trim_report` lists trimmed fields.
- [ ] **Step 2:** Run `python -B scripts/selftest_pack.py` and confirm FAIL.
- [ ] **Step 3:** Implement `trim_checkpoint_meta` in `src/card.py` and integrate into `Store.checkpoint_put` in `src/store.py`.
- [ ] **Step 4:** Run `python -B scripts/selftest_pack.py` and confirm PASS.

---

### Task 5: MCP Tool Integration & HTTP (`core`) vs Stdio (`full`) Profile Split

**Files:**
- Modify: `dsh-rag/src/server.py`
- Modify Tests: `dsh-rag/scripts/selftest_mcp.py`, `dsh-rag/scripts/selftest_http.py`

**Interfaces:**
- Produces in `src/server.py`:
  - `CORE_TOOL_NAMES`: `{"handoff_pack", "handoff_get", "handoff_put", "checkpoint_get", "checkpoint_put", "work_claim", "work_release", "recall", "remember", "memory_update", "memory_recent", "memory_stats", "doctor"}`
  - `tool_profile(transport: str) -> str` (reads `DSH_RAG_TOOL_PROFILE`, defaults to `"core"` for `"http"` and `"full"` for `"stdio"`)
  - New tools `work_claim` and `work_release`
  - Extended optional parameters: `handoff_pack(worktree?)`, `checkpoint_put(worktree?, actor?, claim_id?)`, `handoff_put(worktree?, actor?)`
  - Snapshot saved only when `publication["status"] == "synced"`; claim released only when `publication["status"] == "synced"` and explicit `claim_id` provided.
  - Conflict response includes actionable merge hint for `validation` / `done` and current `expected_revision`.
  - Updated `initialize.instructions` mentioning pre-edit and post-interruption `handoff_pack` checks.

- [ ] **Step 1:** Add tests to `scripts/selftest_http.py` (core profile hides DSH tools from both `tools/list` and `tools/call`; full end-to-end `work_claim` → `checkpoint_put` → `handoff_pack` freshness tail; conflict preserves claim and returns merge hint; schema byte size reduced vs full) and `scripts/selftest_mcp.py` (stdio defaults to `full` and keeps `archive_sessions` & `cache_stats`).
- [ ] **Step 2:** Run `python -B scripts/selftest_mcp.py` and `python -B scripts/selftest_http.py` and confirm FAIL.
- [ ] **Step 3:** Implement tool profile filtering, `work_claim`/`work_release`, freshness snapshot capture/evaluation, conflict merge hints, and updated instructions in `src/server.py`.
- [ ] **Step 4:** Run all selftests (`check_imports`, `selftest_projects`, `selftest_store`, `selftest_pack`, `selftest_archive`, `selftest_mcp`, `selftest_http`, `selftest_collab`, `selftest_plugin.mjs`).

---

### Task 6: Production Rollout, Real Registry Setup & Dual-Agent Relay Verification

**Files:**
- Create: `dsh-rag/data/project-registry.json` (register `_drafts/network-proxy` and `art-studio/video/gardenia-greenfield`)
- Modify: `dsh-rag/docs/tools.md`, `dsh-rag/docs/design.md` (briefly document new tools, profile split, and project registry)

- [ ] **Step 1:** Write `dsh-rag/data/project-registry.json` for active non-top-level projects.
- [ ] **Step 2:** Restart local `workspace-memory` HTTP service (`_services/workspace-memory/start-service.ps1 -Stop` then `-Background`) and verify `/healthz` + `tools/list` (`core` profile) + `handoff_pack` live output.
- [ ] **Step 3:** Run dual-agent relay verification (two isolated Git worktrees + Codex agent collaborating via the upgraded MCP logic) confirming: worktree recognition, stale detection after commit, both validations preserved on sequential finish, failed publish keeps claim active.
- [ ] **Step 4:** Update docs and report verified results + remaining optional cleanup items to the user.
