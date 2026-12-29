"""Preserve an existing MR-Mem TrueSpan dataset via online SQLite backup for incremental compilation."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


def _inspect_truespan_db(db_path: Path) -> tuple[int, int]:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"SQLite integrity check failed for {db_path}")
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        spans = (
            db.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
            if "spans" in tables
            else 0
        )
        blocks = (
            db.execute("SELECT COUNT(*) FROM semantic_blocks").fetchone()[0]
            if "semantic_blocks" in tables
            else 0
        )
        return int(spans), int(blocks)


def prepare(source: Path | str, destination: Path | str, user_id: str) -> dict[str, object]:
    src_root = Path(source).resolve()
    out = Path(destination).resolve()
    if out.exists() or out == src_root or out.is_relative_to(src_root):
        raise ValueError("a new independent destination is required")

    sqlite_files = sorted(src_root.rglob("*.sqlite"))
    if not sqlite_files:
        raise ValueError("source contains no SQLite stores to preserve")

    out.mkdir(parents=True)
    total_spans = 0
    total_blocks = 0
    fingerprints: list[str] = []
    for path in sqlite_files:
        if not path.resolve().is_relative_to(src_root):
            raise ValueError("source path escaped dataset")
        rel = path.relative_to(src_root)
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with (
            closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src_db,
            closing(sqlite3.connect(target)) as dst_db,
        ):
            src_db.backup(dst_db)
        if path.name == "truespan_v41.sqlite":
            sp_cnt, blk_cnt = _inspect_truespan_db(target)
            total_spans += sp_cnt
            total_blocks += blk_cnt
        fingerprints.append(f"{rel.as_posix()}:{total_spans}:{total_blocks}")

    baseline = "atlas-preserved-history:" + hashlib.sha256(
        json.dumps(fingerprints).encode("utf-8")
    ).hexdigest()[:24]
    config = dict(
        data_dir=str(out),
        engine_mode="truespan_v41",
        tenant_isolation="per_user",
        compiler=dict(
            type="command",
            argv=[
                sys.executable,
                "-B",
                str(Path(__file__).resolve().parent / "codex_completion.py"),
                "--state-dir",
                str(out / "incremental-codex-cache"),
            ],
            timeout=900,
            attempts=1,
        ),
    )
    (out / "runtime.incremental.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8"
    )
    report = dict(
        mode="preserved_history_incremental_only",
        engine_mode="truespan_v41",
        preserved_source_count=total_spans,
        preserved_block_count=total_blocks,
        baseline_id=baseline,
        historical_model_calls=0,
        user_id=user_id,
    )
    (out / "incremental-baseline.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--user-id", required=True)
    a = p.parse_args()
    print(json.dumps(prepare(a.source, a.out, a.user_id)))
