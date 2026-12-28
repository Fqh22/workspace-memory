"""重建全文索引（memories_fts）。

什么时候用：`doctor` 报「全文索引 缺 N 条 / 多 N 条」。正常写入路径（remember /
update_memory / checkpoint_put）都会同步维护 FTS，所以出现不一致通常是：
手改过库、进程被强杀、或从旧备份恢复了一半。分词规则更新后也可用此脚本刷新旧行。

用法：
    .venv\\Scripts\\python.exe scripts\\rebuild_fts.py
    .venv\\Scripts\\python.exe scripts\\rebuild_fts.py --dry-run

重建是幂等的：补齐缺失的项目索引，在同一事务中按 memories 全量重算，不动 memories / vectors。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from schema import SCHEMA_VERSION, ensure_project_index, has_project_index  # noqa: E402
from store import DB_PATH, tokenize_zh  # noqa: E402

FTS_DDL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts "
    "USING fts5(title_tok, content_tok, tokenize='unicode61')"
)


def rebuild(path: Path, *, dry_run: bool = False) -> int:
    """Rebuild one consistent snapshot. Never initialize or migrate the target."""
    mode = "ro" if dry_run else "rw"
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True)) as conn:
        if dry_run:
            if not has_project_index(conn):
                print("缺少按项目检索的索引，正式重建时会补齐")
            return conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        conn.execute("PRAGMA temp_store=MEMORY")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise ValueError(f"需要先确认库版本（库 v{version}，代码 v{SCHEMA_VERSION}），未重建索引")
            ensure_project_index(conn)
            conn.execute(FTS_DDL)
            conn.execute("DELETE FROM memories_fts")
            rows = conn.execute("SELECT id, title, content FROM memories")
            conn.executemany(
                "INSERT INTO memories_fts(rowid, title_tok, content_tok) VALUES (?,?,?)",
                ((mid, tokenize_zh(title), tokenize_zh(content)) for mid, title, content in rows),
            )
            return conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    args = ap.parse_args()
    if not DB_PATH.is_file():
        print(f"未找到记忆库：{DB_PATH}", file=sys.stderr)
        return 1
    try:
        count = rebuild(DB_PATH, dry_run=args.dry_run)
    except (ValueError, sqlite3.Error) as exc:
        print(f"索引检查或重建失败：{exc}", file=sys.stderr)
        return 1
    print(f"将重建 {count} 条全文索引（dry-run，未写库）" if args.dry_run else f"已重建 {count} 条全文索引")
    return 0


if __name__ == "__main__":
    sys.exit(main())
