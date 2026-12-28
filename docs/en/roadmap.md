# Roadmap

> Core invariants and scope boundaries live in `docs/product-charter.md`; detailed release notes live in [CHANGELOG.md](../../CHANGELOG.md).

## Delivered Milestones

| Release | Focus |
|---|---|
| `v1.3.0` | Project-scoped `recall` by default, `--lite` 5-tool mode, unified Git freshness checks, local multi-client `demo` |
| `v1.4.0` | English-first defaults (`WORKSPACE_MEMORY_LANG=zh` for Chinese), 7-client setup, MCP Prompts/Resources, and `agentskills.io` skill |
| `v1.4.1`–`v1.5.0` | SQLite Schema v8 invariants, `expires_at` review reminders, `helpful`/`stale` feedback reranking, concurrency & Hypothesis fuzz suites |
| `v1.5.1` | Core slimming (4 lightweight runtime deps + pure local FTS5), stateless Streamable HTTP default, pitfall `resolve`/`reopen` lifecycle, and `disk_drifted` manual-edit protection |
| `v1.5.2` | On-demand history, handoff budgets and omitted guardrails, scoped retrieval and [index maintenance](ops.md#existing-databases-and-search-indexes) |

## Active Iteration (`1.5.x` Retrieval Quality)

Goal: **surface relevant history reliably while returning empty cleanly on unanswerable queries**, keeping 4 runtime dependencies, zero background LLMs, and the 1000-token default pack budget unchanged.

### Stage 1: Retrieval & Transparency (no schema/format changes)

- Share a unified relevance gate between `recall` (moderate) and `handoff_pack(query=...)` (strict) to cut unanswerable stopword false positives (`<= 10%` target).
- Add CamelCase identifier splitting in `tokenize_zh` (without indexing all CJK unigrams) and fix `path_score` ordering (`exact > single * > recursive ** > dir`).
- Surface an on-demand hint when pack budgets omit project guardrails; run [80 offline checks and 12 additional cases](../../tests/test_retrieval_regression.py) in CI. Previously inspected holdouts now count as regression cases.
- Streamline `HANDOFF.md` and project docs around clear document boundaries.

### Stage 2 (conditional): Optional Write-Time Retrieval Cues

- Fixed-query replay still shows misses on low-overlap paraphrases. The title-derived cue experiment used isolated database copies. The write format is unchanged.
- Run an isolated A/B/C blind-write experiment (current vs. Stage 1 vs. Stage 1 + optional `aliases`), adopting only if gains are consistent without increasing unanswerable false positives.

## Ongoing Validation

1. Track real-session first-step accuracy and repeated-explanation counts across client handoffs.
2. Collect verified client compatibility reports across Claude Code, Codex, Antigravity, Cursor, VS Code, Gemini CLI, and OpenCode (`.github/ISSUE_TEMPLATE/client_report.yml`).
