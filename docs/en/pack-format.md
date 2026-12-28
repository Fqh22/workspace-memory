# Context Pack Format

`src/card.py` builds the payload returned by `handoff_pack`. Layers are ordered from most stable to most volatile so multi-turn sessions can reuse prompt-prefix caches.

## Section Order

| Order | Section | Source |
| --- | --- | --- |
| 0 | `baseline` | Stable baseline from managed `HANDOFF.md` (falls back to SQLite) |
| 1 | `facts` | Default `auto` needs an absolute worktree matching a registered project or top-level Git repository, including linked worktrees. Only explicitly saved project decisions and pitfalls without inferred ownership or path bindings qualify. Explicit `on` also enables facts and todos. Use `off` to disable. |
| 2 | `card` | Published `HANDOFF.md` body (falls back to SQLite handoff record) |
| 3 | `next` | Current checkpoint's `next` list when no card exists |

Empty sections are omitted. Unmanaged `HANDOFF.md` files are read verbatim. Passing `with_meta=true` adds memory IDs to fact headers.

## Adaptive Budget & Deterministic Output

- **Adaptive token estimate**: `est_tokens()` and pack budget trimming estimate ~`1.6` chars/token for CJK characters and ~`4.0` chars/token for Latin/code text, adding the costs for the two character groups.
- **Default budgets**: `1000` tokens for MCP `handoff_pack`; `1000` tokens for `resume` and `SessionStart` hooks.
- **Truncation priority**: Use `pack --worktree <absolute-directory>` in the CLI. Expired, overdue or malformed review dates exclude records from facts. Prefer guardrails, then decisions and pitfalls, newest first within each tier. Skip oversized records whole and render selected records chronologically. Reserve up to 20% after the header (up to 160 estimated tokens) for these priorities before trimming the baseline and card, preserving `Goal` / `Next` / `Validation` (or Chinese equivalents `当前目标` / `下一步` / `验收结果`). Full cards are always available via `handoff_get`.
- The body budget includes targeted excerpts. The fixed header remains even when the budget is smaller than the header. Version, freshness, and diagnostic lines appended by MCP or hooks are outside this budget.
- `guardrailsTotal`, `guardrailsShown`, and `guardrailsOmitted` count eligible rules, rules shown in the facts section, and rules left out, including overflow beyond the candidate limit (40 by default). Automatic opening packs exclude path-specific rules. Use `preview` to check coverage for MCP and SessionStart.
- **Deterministic hash**: Identical inputs produce identical bytes; `version` is the first 8 hex chars of SHA-256.

## Language & Response Tail

Set `WORKSPACE_MEMORY_LANG=zh` for Chinese headers and freshness lines; default is English (`en`).

Outside the cacheable prefix, `handoff_pack` appends the pack summary line, freshness indicator (`fresh` / `stale` / `unknown`), active `work_claims`, and `expected_revision` (SHA-256 of `HANDOFF.md` bytes, or `missing` before first publish). Hooks strip runtime PID diagnostics before injecting into model context.

### Writing and resuming

Send the goal with an optional stage (discussion, decided, authorized or completed). The goal carries the stage as a prefix. Record approval scope and check the current request before acting. Keep blockers, progress and open hypotheses in the handoff.

Check recall with record_usage=false before saving non-obvious evidence and limitations. Reserve priority=guardrail for explicit constraints. Optional summary and revisit_when fields each take up to 240 characters. Identical text does not update metadata. Pins are project only. Check skipped_pins for one-based failures.

Verified auto packs with a board and a budget up to 1000 prioritize eligible guardrails and select at most one other decision or pitfall, newest first. A normal entry over 160 estimated tokens or a fifth of the budget stays in recall. Budget trimming still applies. Use a larger budget for the wider selection or query for history. Follow recall IDs to read full evidence.
