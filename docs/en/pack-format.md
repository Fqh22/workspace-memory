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

- **Adaptive token estimate**: `est_tokens()` and pack budget trimming estimate ~`1.6` chars/token for CJK characters and ~`4.0` chars/token for Latin/code text, interpolating by the actual CJK ratio of the pack content.
- **Default budgets**: `3000` tokens for MCP `handoff_pack`; `1000` tokens for `resume` and `SessionStart` hooks.
- **Truncation priority**: Use `pack --worktree <absolute-directory>` in the CLI. Expired, overdue or malformed review dates exclude records from facts. Prefer guardrails, then decisions and pitfalls, newest first within each tier. Skip oversized records whole and render selected records chronologically. Reserve up to 20% after the header (480 characters maximum) for these priorities before trimming the baseline and card, preserving `Goal` / `Next` / `Validation` (or Chinese equivalents `当前目标` / `下一步` / `验收结果`). Full cards are always available via `handoff_get`.
- **Deterministic hash**: Identical inputs produce identical bytes; `version` is the first 8 hex chars of SHA-256.

## Language & Response Tail

Set `WORKSPACE_MEMORY_LANG=zh` for Chinese headers and freshness lines; default is English (`en`).

Outside the cacheable prefix, `handoff_pack` appends the pack summary line, freshness indicator (`fresh` / `stale` / `unknown`), active `work_claims`, and `expected_revision` (SHA-256 of `HANDOFF.md` bytes, or `missing` before first publish). Hooks strip runtime PID diagnostics before injecting into model context.
