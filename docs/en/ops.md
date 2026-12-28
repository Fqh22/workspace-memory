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
- **v8 consistency & split error log**: `doctor` verifies `Active singletons`, `Superseded handoffs`, `Snapshot coverage`, and `Expiring memories` (7-day review window). Warnings and errors are isolated to `logs/errors.log` (2 MB rotating, 3 backups).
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
- `backup` uses SQLite's online backup API and includes the project registry and aliases when present. Save handoffs, hook state and client settings separately. The procedure below includes snapshot and recovery commands.

## Existing databases and search indexes

**Rebuild only when needed.** Version 1.5.2 keeps schema v8. New and updated records use the new tokenizer. Opening a database leaves existing index entries in place. Rebuild once to find older identifiers such as `HTTPServerError` by `server`, or if `doctor` reports a missing project index or missing or stray full-text rows. Otherwise skip this procedure.

**1. Identify the database.** With an installed CLI, run `uvx workspace-memory doctor` from the original project and check `db` in the JSON output. For shared HTTP, check the target server's `/healthz`. Run the remaining commands from the [v1.5.2 source checkout](https://github.com/Fqh22/workspace-memory/tree/v1.5.2) with `requirements.txt` installed. The maintenance script ships in the checkout. Source and installed defaults can point to different databases.

Choose one shell block in a temporary terminal. Replace the examples with your actual paths. Set `WORKSPACE_MEMORY_DATA` to the original registry directory and `WORKSPACE_MEMORY_DB` to the existing file. For a custom filename or location, set the absolute database path directly.

```powershell
$env:WORKSPACE_MEMORY_DATA = 'C:\private\wm'
$env:WORKSPACE_MEMORY_DB = Join-Path $env:WORKSPACE_MEMORY_DATA 'memory.db'
```

```sh
export WORKSPACE_MEMORY_DATA="/private/wm"
export WORKSPACE_MEMORY_DB="$WORKSPACE_MEMORY_DATA/memory.db"
```

**2. Run the read-only checks one at a time.** Confirm the first command prints the intended path and schema version `8`. For other versions, take a separate backup and check migration requirements first. The dry run counts rows and flags a missing project index. It cannot confirm schema compatibility or how old rows were tokenized. Stop on any error, unexpected path or suspicious count.

```sh
python -B -c "import os, pathlib, sqlite3; p=pathlib.Path(os.environ['WORKSPACE_MEMORY_DB']).resolve(); c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True); print(p, c.execute('PRAGMA user_version').fetchone()[0]); c.close()"
python -B scripts/rebuild_fts.py --dry-run
```

**3. Pause writes and back up.** `--keep 0` preserves existing snapshots. Save the returned `path` and check that `quickCheck` is `ok`.

```sh
python -B src/cli.py backup --keep 0
```

Replace `SNAPSHOT_PATH` with that snapshot directory containing `manifest.json`. Proceed only if `verified` is `true`.

```sh
python -B src/cli.py backup-restore --snapshot "SNAPSHOT_PATH" --verify-only
```

**4. Rebuild and verify.** One transaction refreshes full-text search and repairs a missing project index. Memory text, status and usage counts are preserved. Other writers may wait. Failure rolls back the transaction.

```sh
python -B scripts/rebuild_fts.py
python -B src/cli.py doctor
```

Confirm the count matches the dry run. Check that `doctor` reports the same file, zero missing and stray FTS rows, and no missing project index warning. Before resuming writes, try a component of a known older identifier. On an MCP server using that database, pass the project and `record_usage=false` to `recall` to preserve usage counts.

**If recovery is necessary**, stop all processes using the database and keep a copy of its current state. Replace `--verify-only` in the verification command with `--dry-run` for a preview. Confirm both target and snapshot before substituting `--apply`. Restoration overwrites changes since the snapshot. Run `doctor` again and close the temporary terminal.

## Upgrades & Rollback

- **Installed CLI**: Run `uvx --refresh workspace-memory --help` and check `uvx workspace-memory --version`. Existing `<!-- dsh-rag: ... -->` cards and `["--offline", "workspace-memory"]` MCP configs remain compatible and can be upgraded cleanly.
- **HTTP server**: Restart the server process after upgrading, verify `GET http://127.0.0.1:8765/healthz`, and run `doctor --plain`.
- **Rollback**: Stop writers, restore matching code and SQLite snapshot, restart, and verify with `doctor --plain`.
