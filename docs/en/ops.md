# Operations & Troubleshooting

## Health Checks & Status

```sh
# Inspect integrations, MCP routing, store_id consistency, duplicates/conflicts, and DB health
uvx workspace-memory doctor --plain

# Inspect freshness status, active claims, 7-day MCP writes, and hook counts
uvx workspace-memory status --stats --plain

# Inspect human summary, read-only path preview, or raw machine context
uvx workspace-memory resume
uvx workspace-memory resume --path src/pay.py
uvx workspace-memory resume --full
```

- `doctor --plain` distinguishes configured-but-unobserved hooks, observed events, disabled routes (e.g. Codex `enabled = false`), duplicate entries, and conflicting configurations.
- **v8 consistency & split error log**: `doctor` verifies `Active singletons`, `Stale vectors`, `Superseded handoffs`, `Snapshot coverage`, and `Expiring memories` (7-day review window). Warnings and errors are isolated to `logs/errors.log` (2 MB rotating, 3 backups).
- Cross-client `store_id` checks compare the CLI store with reachable loopback HTTP endpoints so split-brain setups surface immediately.
- `status --stats --plain` reports UTC 7-day MCP write outcomes (`synced`, `auto-merged`, `conflicts`) and cumulative hook counts.

## Common Troubleshooting

1. **Hook fails after clearing `uv` cache**: Hooks run `uvx --offline` for low latency. Run `uvx --refresh workspace-memory --help` once, restart the client, and re-run `uvx workspace-memory doctor --plain`.
2. **Duplicate or conflicting Antigravity registrations**:
   - Identical managed stdio entries (including legacy `["--offline", "workspace-memory"]` paired with `["workspace-memory"]`): run `uvx workspace-memory setup antigravity --dry-run` and `setup antigravity` to remove only the unchanged project copy.
   - Conflicting targets: hooks fail open with `{}`; keep one registration manually and re-check with `doctor --plain`.
3. **Loopback HTTP server temporarily stopped**: Hooks fail open without blocking edits and never silently fall back to a different SQLite database. Restart `uvx --from workspace-memory workspace-memory-server --http 127.0.0.1:8765`.
4. **Codex hook prints nothing**: Check whether `enabled = false` is set in `.codex/config.toml` or `CODEX_HOME/config.toml`.

## Cleanup & Removal

Do not blindly delete `~/.workspace-memory/`—it may serve multiple repositories and hold setup receipts under `integrations/`.

1. **Remove integrations from one repository** (keeps `HANDOFF.md` and memory):
   ```sh
   uvx workspace-memory uninstall --dry-run
   uvx workspace-memory uninstall
   ```
2. **Archive stale memories** (dry-run by default; `--apply` soft-archives and is reversible):
   ```sh
   uvx workspace-memory cleanup                  # preview candidates, neverUsedOld.items, stale paths & feedback
   uvx workspace-memory cleanup --stale-paths
   uvx workspace-memory cleanup --stale-feedback # include memories where stale > helpful
   uvx workspace-memory cleanup --apply
   uvx workspace-memory restore --id 123
   ```
3. **Delete one project's memories**: `uvx workspace-memory prune --project <name> --confirm` (creates an automatic SQLite snapshot backup first).

## Backups & Recovery

- Files to back up: `memory.db`, `*.hooks.sqlite3`, `integrations/`, `handoffs/`, optional `last_pack.txt`, and each repository's `HANDOFF.md`.
- SQLite runs in WAL mode: stop writers or use the SQLite online backup API for consistent snapshots.
- Verify restored databases with `uvx workspace-memory doctor --plain` and `uvx workspace-memory resume`.
- **Portable project bundles** (redacts home paths and secret-like tokens by default; idempotent import):
  ```sh
  python src/cli.py export --project <name> --output project.bundle.json
  python src/cli.py import --file project.bundle.json --dry-run
  python src/cli.py import --file project.bundle.json --write-handoff
  ```

## Optional Vector Index Maintenance

Vectors default to `off` and require zero maintenance. When `WORKSPACE_MEMORY_EMBED=openai` is enabled:

```sh
python scripts/backfill_vectors.py   # Embed active records missing vectors for the current model
python scripts/reembed.py            # Recompute all vectors after changing model or dimensions
```

## Upgrades & Rollback

- **Installed CLI**: Run `uvx --refresh workspace-memory --help` and check `uvx workspace-memory --version`. Existing `<!-- dsh-rag: ... -->` cards and `["--offline", "workspace-memory"]` MCP configs remain compatible and can be upgraded cleanly.
- **HTTP server**: Restart the server process after upgrading, verify `GET http://127.0.0.1:8765/healthz`, and run `doctor --plain`.
- **Rollback**: Stop writers, restore matching code and SQLite snapshot, restart, and verify with `doctor --plain`.
